"""
PDF Data Ingestion Pipeline for Azure AI Search

This script processes PDF architecture documents from Azure Blob Storage and indexes them
into Azure AI Search for retrieval by the architecture recommendation agent.

SECURITY ENHANCEMENTS:
- Uses Managed Identity (DefaultAzureCredential) instead of API keys
- Blob Storage accessed via managed identity (no connection strings)
- No hardcoded credentials
- Proper input validation
- Configuration validation before processing
- Structured error handling and logging
- Resource cleanup and memory management

Process Flow:
1. Validate configuration and Azure service access
2. Check blob storage for recent PDFs (last 24 hours)
3. Extract text and diagrams using Azure Document Intelligence
4. Use Azure OpenAI to extract architecture details and generate summaries
5. Generate embeddings and upload to Azure AI Search
6. Upload architecture diagram images to output blob container
"""

import os
import io
import uuid
import fitz
import json
import base64
import gc
import logging
import sys
from pydantic import BaseModel
from typing import List, Dict, Any, Tuple, Optional
from dotenv import load_dotenv
from datetime import datetime, timedelta
from pathlib import Path

# Azure SDK imports
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeResult
from openai import AzureOpenAI
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    SimpleField,
    SearchFieldDataType,
    SearchableField,
    SearchField,
    VectorSearch,
    HnswAlgorithmConfiguration,
    VectorSearchProfile,
    SemanticConfiguration,
    SemanticPrioritizedFields,
    SemanticField,
    SemanticSearch,
    SearchIndex
)
from azure.identity import DefaultAzureCredential
from azure.identity import get_bearer_token_provider
from azure.storage.blob import BlobServiceClient
from azure.core.exceptions import AzureError

# Import security utilities
sys.path.insert(0, str(Path(__file__).parent / "utils"))
from config_validator import ConfigValidator, DATA_PIPELINE_CONFIG

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

# Load environment variables
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

# Constants
DEFAULT_DPI = 300
DEFAULT_LOOKBACK_HOURS = 24
AZURE_OPENAI_EMBEDDING_DIMENSIONS = 3072
VECTOR_CONFIG_NAME = "arch-hnsw"
GPT_MODEL_DEPLOYMENT = "gpt-4o-2"  # TODO: Move to environment variable
API_VERSION = "2024-12-01-preview"


# Pydantic models for structured outputs
class ArchitectureSchema(BaseModel):
    """Schema for extracted architecture information."""
    name: str
    azure_services: str
    non_azure_services: str


class ArchitectureExtraction(BaseModel):
    """Container for multiple architecture extractions."""
    extracted_architectures: List[ArchitectureSchema]


class ArchitectureImagesSchema(BaseModel):
    """Schema for AI-generated architecture summaries."""
    name: str
    summary: str


class ArchitectureAISummaries(BaseModel):
    """Container for multiple architecture summaries."""
    extracted_architecture_summaries: List[ArchitectureImagesSchema]


# System prompts for AI processing
ARCHITECTURE_EXTRACTION_SYSTEM_PROMPT = """
You are provided with the OCR content and Section Headings of a PDF containing software architecture diagrams. Your job is to use the Sections Headings of the PDF to identify
all the different services being used in the architecture diagrams. In the full page ocr content, the section heading for an architecture diagram will always
be followed by the architecture diagram which will contain the different services being used in a particular workflow.
Use the section headings to identify the beginning of each diagram in the full ocr content. Not all section headings will be for architecture diagrams and some will be for  supplemental content.
Only extract the service names from the contents of each architecture diagram and ignore any content used to describe the workflow.
Split the service names between Azure and non-Azure services.
Note: Azure Cloud is not a service, it is a cloud platform. Do not include it in the list of services.

Output Format: Must strictly adhere to the json schema.
"""

SYSTEM_PROMPT_ARCH_SUMMARY = """
You will receive an image that contains one or more software‑architecture diagrams.
Your tasks:
1. Detect every architecture diagram in the image (usually separated by a visible title).
2. For each diagram, produce an AI summary that includes:
   • Architecture Name (exact title text you see).
   • Detailed explanation of the workflow of the architecture diagram.

Format:
Architecture Name: <title>
Summary: <detailed explanation>

Return the summaries in the order the diagrams appear (top‑to‑bottom, left‑to‑right).
If no diagram or services are detected, reply "No architecture diagram recognized".
"""


class AzureServiceClients:
    """
    Container for Azure service clients with managed identity authentication.

    This class initializes all required Azure service clients using DefaultAzureCredential
    for secure, keyless authentication.
    """

    def __init__(self):
        """Initialize all Azure service clients with managed identity."""
        logger.info("🔐 Initializing Azure service clients with managed identity...")

        # Validate configuration first
        logger.info("🔍 Validating configuration...")
        ConfigValidator.validate_and_log(DATA_PIPELINE_CONFIG, logger)

        # Initialize managed identity credential
        self.credential = DefaultAzureCredential()
        logger.info("✅ DefaultAzureCredential initialized")

        # Initialize clients
        self._init_document_intelligence_client()
        self._init_openai_client()
        self._init_search_clients()
        self._init_blob_client()

        logger.info("✅ All Azure service clients initialized successfully")

    def _init_document_intelligence_client(self):
        """Initialize Azure Document Intelligence client with managed identity."""
        try:
            endpoint = os.environ["Azure_Document_Intelligence_Endpoint"]

            self.adi_client = DocumentIntelligenceClient(
                endpoint=endpoint,
                credential=self.credential  # ✅ Managed Identity
            )

            logger.info(f"✅ Document Intelligence client initialized")
            logger.info(f"   Endpoint: {endpoint}")
            logger.info(f"   Auth: Managed Identity (DefaultAzureCredential)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Document Intelligence client: {e}")

    def _init_openai_client(self):
        """Initialize Azure OpenAI client with managed identity."""
        try:
            endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
            self.embedding_deployment = os.environ["Azure_OpenAI_Embedding_Deployment_Name"]

            # Get GPT deployment from environment or use default
            self.gpt_deployment = os.environ.get("AZURE_OPENAI_GPT_DEPLOYMENT", GPT_MODEL_DEPLOYMENT)

            # Azure OpenAI with managed identity using token provider
            token_provider = get_bearer_token_provider(
                self.credential,
                "https://cognitiveservices.azure.com/.default"
            )

            self.aoai_client = AzureOpenAI(
                azure_endpoint=endpoint,
                azure_ad_token_provider=token_provider,  # ✅ Managed Identity
                api_version=API_VERSION
            )

            logger.info(f"✅ Azure OpenAI client initialized")
            logger.info(f"   Endpoint: {endpoint}")
            logger.info(f"   GPT Deployment: {self.gpt_deployment}")
            logger.info(f"   Embedding Deployment: {self.embedding_deployment}")
            logger.info(f"   Auth: Managed Identity (Azure AD token provider)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Azure OpenAI client: {e}")

    def _init_search_clients(self):
        """Initialize Azure AI Search clients with managed identity."""
        try:
            search_endpoint = os.environ["AZURE_AI_SEARCH_ENDPOINT"]
            self.index_name = os.environ["AZURE_AI_SEARCH_INDEX_NAME"]

            # Index client for creating/updating index schema
            self.index_client = SearchIndexClient(
                endpoint=search_endpoint,
                credential=self.credential  # ✅ Managed Identity
            )

            # Search client for uploading documents
            self.search_client = SearchClient(
                endpoint=search_endpoint,
                index_name=self.index_name,
                credential=self.credential  # ✅ Managed Identity
            )

            logger.info(f"✅ Azure AI Search clients initialized")
            logger.info(f"   Endpoint: {search_endpoint}")
            logger.info(f"   Index: {self.index_name}")
            logger.info(f"   Auth: Managed Identity (DefaultAzureCredential)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Azure AI Search clients: {e}")

    def _init_blob_client(self):
        """Initialize Azure Blob Storage client with managed identity."""
        try:
            self.storage_account_name = os.environ["STORAGE_ACCOUNT_NAME"]
            self.output_container_name = os.environ["Azure_Blob_output_container_name"]
            self.input_container_name = os.environ["Azure_Blob_input_container_name"]

            # Construct account URL
            account_url = f"https://{self.storage_account_name}.blob.core.windows.net"

            self.blob_service_client = BlobServiceClient(
                account_url=account_url,
                credential=self.credential  # ✅ Managed Identity (no connection string!)
            )

            logger.info(f"✅ Blob Storage client initialized")
            logger.info(f"   Account: {self.storage_account_name}")
            logger.info(f"   Input Container: {self.input_container_name}")
            logger.info(f"   Output Container: {self.output_container_name}")
            logger.info(f"   Auth: Managed Identity (DefaultAzureCredential)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Blob Storage client: {e}")


class DataPipeline:
    """
    Main data processing pipeline for architecture document ingestion.

    This class orchestrates the entire process from PDF extraction to search indexing.
    """

    def __init__(self, clients: AzureServiceClients):
        """
        Initialize the data pipeline.

        Args:
            clients: Initialized Azure service clients
        """
        self.clients = clients
        logger.info("📋 Data pipeline initialized")

    def create_or_update_search_index(self) -> None:
        """
        Create or update the Azure AI Search index with vector and semantic search capabilities.

        Raises:
            RuntimeError: If index creation/update fails
        """
        try:
            # Check if index already exists
            try:
                existing_index = self.clients.index_client.get_index(self.clients.index_name)
                logger.info(f"✅ Index '{self.clients.index_name}' already exists")
                return
            except:
                logger.info(f"📝 Creating new index: {self.clients.index_name}")

            # Define index fields
            fields = [
                SimpleField(name="id", type=SearchFieldDataType.String, key=True),
                SimpleField(
                    name="name",
                    type=SearchFieldDataType.String,
                    searchable=True,
                    filterable=True
                ),
                SimpleField(
                    name="architecture_url",
                    type=SearchFieldDataType.String,
                    searchable=True,
                    filterable=True
                ),
                SearchableField(name="content", type=SearchFieldDataType.String),
                SearchField(
                    name="content_vector",
                    type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
                    searchable=True,
                    vector_search_dimensions=AZURE_OPENAI_EMBEDDING_DIMENSIONS,
                    vector_search_profile_name="myHnswProfile"
                )
            ]

            # Configure vector search
            vector_search = VectorSearch(
                algorithms=[
                    HnswAlgorithmConfiguration(name="myHnsw")
                ],
                profiles=[
                    VectorSearchProfile(
                        name="myHnswProfile",
                        algorithm_configuration_name="myHnsw",
                    )
                ]
            )

            # Configure semantic search
            semantic_config = SemanticConfiguration(
                name="my-semantic-config",
                prioritized_fields=SemanticPrioritizedFields(
                    title_field=SemanticField(field_name="name"),
                    content_fields=[SemanticField(field_name="content")]
                )
            )

            semantic_search = SemanticSearch(configurations=[semantic_config])

            # Create index
            index = SearchIndex(
                name=self.clients.index_name,
                fields=fields,
                vector_search=vector_search,
                semantic_search=semantic_search
            )

            index_result = self.clients.index_client.create_or_update_index(index)
            logger.info(f"✅ Index '{index_result.name}' created successfully")

        except AzureError as e:
            logger.error(f"❌ Azure error creating/updating index: {e}")
            raise RuntimeError(f"Failed to create/update search index: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error creating/updating index: {e}")
            raise RuntimeError(f"Failed to create/update search index: {e}")

    def get_recent_pdfs_from_blob(self, hours: int = DEFAULT_LOOKBACK_HOURS) -> List[Tuple[str, bytes]]:
        """
        Retrieve PDFs from blob storage that were updated within the specified time window.

        Args:
            hours: Number of hours to look back (default 24)

        Returns:
            List of tuples containing (blob_name, blob_data)

        Raises:
            RuntimeError: If blob retrieval fails
        """
        cutoff_time = datetime.now() - timedelta(hours=hours)
        recent_pdfs = []

        try:
            container_client = self.clients.blob_service_client.get_container_client(
                self.clients.input_container_name
            )

            logger.info(f"🔍 Checking for PDFs modified in last {hours} hours...")

            # List all blobs in the container
            blobs = container_client.list_blobs(include=['metadata'])

            for blob in blobs:
                # Check if it's a PDF file and was modified recently
                if (blob.name.lower().endswith('.pdf') and
                    blob.last_modified.replace(tzinfo=None) > cutoff_time):

                    logger.info(f"📄 Found recent PDF: {blob.name} (modified: {blob.last_modified})")

                    # Download the blob data
                    blob_client = container_client.get_blob_client(blob.name)
                    blob_data = blob_client.download_blob().readall()

                    recent_pdfs.append((blob.name, blob_data))

            logger.info(f"✅ Found {len(recent_pdfs)} recent PDF(s)")

        except AzureError as e:
            logger.error(f"❌ Azure error reading from blob storage: {e}")
            raise RuntimeError(f"Failed to retrieve PDFs from blob storage: {e}")
        except Exception as e:
            logger.error(f"❌ Error reading from blob storage: {e}")
            raise RuntimeError(f"Failed to retrieve PDFs from blob storage: {e}")

        return recent_pdfs

    def get_ocr_from_adi_bytes(self, pdf_bytes: bytes) -> Tuple[List[str], List[dict], AnalyzeResult]:
        """
        Extract OCR text and figure bounding boxes from PDF using Document Intelligence.

        Args:
            pdf_bytes: PDF file content as bytes

        Returns:
            Tuple of (section_headings, fig_bounding_boxes, analyze_result)

        Raises:
            RuntimeError: If OCR extraction fails
        """
        try:
            logger.info("📖 Analyzing PDF with Document Intelligence...")

            poller = self.clients.adi_client.begin_analyze_document(
                "prebuilt-layout",
                body=pdf_bytes
            )

            result = poller.result()

            # Extract section headings
            section_headings = []
            for paragraph in result.paragraphs:
                if getattr(paragraph, "role", None) == "sectionHeading":
                    section_headings.append(paragraph.content)

            # Extract figure bounding boxes
            fig_bounding_boxes = []
            for fig in (getattr(result, "figures", None) or []):
                caption = getattr(fig, "caption", None)
                bounding_box = fig["boundingRegions"][0]
                fig_bounding_boxes.append(bounding_box)
                if caption and getattr(caption, "content", None):
                    section_headings.append(caption.content)

            logger.info(f"✅ OCR completed: {len(section_headings)} headings, {len(fig_bounding_boxes)} figures")

            return section_headings, fig_bounding_boxes, result

        except AzureError as e:
            logger.error(f"❌ Azure error during OCR: {e}")
            raise RuntimeError(f"OCR extraction failed: {e}")
        except Exception as e:
            logger.error(f"❌ Error during OCR: {e}")
            raise RuntimeError(f"OCR extraction failed: {e}")

    @staticmethod
    def _to_points(poly) -> List[fitz.Point]:
        """
        Convert polygon coordinates to fitz.Point list.

        Args:
            poly: Flat list [x1,y1,x2,y2,x3,y3,x4,y4] or list of 4 (x,y) tuples

        Returns:
            List of fitz.Point objects

        Raises:
            ValueError: If polygon format is invalid
        """
        if isinstance(poly, (list, tuple)) and len(poly) == 8 and all(isinstance(v, (int, float)) for v in poly):
            # flatten → pairs
            poly = list(zip(poly[0::2], poly[1::2]))

        if len(poly) != 4:
            raise ValueError("polygon must contain four points")

        return [fitz.Point(x * 72, y * 72) for x, y in poly]

    def pdf_to_figures(
        self,
        pdf_bytes: bytes,
        file_name: Path,
        fig_bounding_boxes: List[dict],
        dpi: int = DEFAULT_DPI
    ) -> List[Tuple[str, bytes]]:
        """
        Extract figures from PDF based on bounding boxes.

        Args:
            pdf_bytes: PDF file content
            file_name: Name of the PDF file
            fig_bounding_boxes: List of figure bounding boxes from OCR
            dpi: DPI for image extraction

        Returns:
            List of tuples containing (figure_name, png_bytes)
        """
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        figure_images = []

        try:
            for fig_idx, fig_bounding_box in enumerate(fig_bounding_boxes):
                quad = self._to_points(fig_bounding_box["polygon"])
                page = doc[fig_bounding_box["pageNumber"] - 1]
                xs, ys = zip(*quad)
                bbox = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                pix = page.get_pixmap(matrix=mat, clip=bbox, alpha=False)
                out_fig_name = f"{file_name.stem}_{fig_idx:03}.png"
                figure_images.append((out_fig_name, pix.tobytes("png")))

            logger.debug(f"✅ Extracted {len(figure_images)} figures from PDF")

        finally:
            doc.close()

        return figure_images

    def pdf_to_pngs_from_bytes(
        self,
        pdf_bytes: bytes,
        file_name: Path,
        fig_bounding_boxes: List[dict],
        dpi: int = DEFAULT_DPI
    ) -> Tuple[List[Tuple[str, bytes]], List[Tuple[str, bytes]]]:
        """
        Convert PDF pages to PNG images and extract figures.

        Args:
            pdf_bytes: PDF file content
            file_name: Name of the PDF file
            fig_bounding_boxes: List of figure bounding boxes from OCR
            dpi: DPI for image extraction

        Returns:
            Tuple of (page_images, figure_images)
        """
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        page_images = []

        try:
            # Extract page images
            for page_idx in range(len(doc)):
                page = doc[page_idx]
                pix = doc.load_page(page_idx).get_pixmap(matrix=mat, alpha=False)
                png_bytes = pix.tobytes("png")
                output_page_name = f"{file_name.stem}_{page_idx:03}.png"
                page_images.append((output_page_name, png_bytes))

            logger.debug(f"✅ Converted {len(page_images)} pages to PNG")

            # Extract figures
            figure_images = self.pdf_to_figures(pdf_bytes, file_name, fig_bounding_boxes, dpi=dpi)

        finally:
            doc.close()

        return page_images, figure_images

    def architecture_extraction_with_ocr(
        self,
        ocr_content: str,
        section_headings: List[str]
    ) -> List[dict]:
        """
        Extract architecture information from OCR content using Azure OpenAI.

        Args:
            ocr_content: Full OCR content from PDF
            section_headings: List of section headings

        Returns:
            List of extracted architecture dictionaries

        Raises:
            RuntimeError: If extraction fails
        """
        try:
            logger.info("🏗️ Extracting architecture information...")

            user_message = (
                "Section Headings of PDF:\n"
                f"{chr(10).join(section_headings)}\n\n"
                "Full OCR Content:\n"
                f"{ocr_content}"
            )

            response = self.clients.aoai_client.beta.chat.completions.parse(
                model=self.clients.gpt_deployment,
                messages=[
                    {"role": "system", "content": ARCHITECTURE_EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.2,
                max_tokens=2500,
                response_format=ArchitectureExtraction
            )

            result = json.loads(response.choices[0].message.content)
            extracted_architectures = result["extracted_architectures"]

            logger.info(f"✅ Extracted {len(extracted_architectures)} architectures")

            return extracted_architectures

        except Exception as e:
            logger.error(f"❌ Error extracting architecture information: {e}")
            raise RuntimeError(f"Architecture extraction failed: {e}")

    def architecture_ai_summaries_with_images(
        self,
        page_images: List[Tuple[str, bytes]]
    ) -> List[dict]:
        """
        Generate AI summaries of architecture diagrams from page images.

        Args:
            page_images: List of (image_name, png_bytes) tuples

        Returns:
            List of architecture summary dictionaries

        Raises:
            RuntimeError: If summary generation fails
        """
        try:
            logger.info(f"🤖 Generating AI summaries for {len(page_images)} images...")

            architecture_ai_summaries = []

            for image_name, png_bytes in page_images:
                image_base64 = base64.b64encode(png_bytes).decode("utf-8")

                messages = [
                    {"role": "system", "content": SYSTEM_PROMPT_ARCH_SUMMARY},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Here is the architecture diagram image:"},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{image_base64}"},
                            },
                        ],
                    },
                ]

                response = self.clients.aoai_client.beta.chat.completions.parse(
                    model=self.clients.gpt_deployment,
                    messages=messages,
                    temperature=0.2,
                    max_tokens=2500,
                    response_format=ArchitectureAISummaries
                )

                reply = json.loads(response.choices[0].message.content)
                architecture_ai_summaries.extend(reply["extracted_architecture_summaries"])

            logger.info(f"✅ Generated {len(architecture_ai_summaries)} AI summaries")

            return architecture_ai_summaries

        except Exception as e:
            logger.error(f"❌ Error generating AI summaries: {e}")
            raise RuntimeError(f"AI summary generation failed: {e}")

    def build_and_push_docs(
        self,
        extracted_architectures: List[dict],
        architecture_ai_summaries: List[dict],
        figure_images: List[Tuple[str, bytes]],
        file_name: Path
    ) -> None:
        """
        Build search documents and upload to Azure AI Search and Blob Storage.

        Args:
            extracted_architectures: List of extracted architecture dictionaries
            architecture_ai_summaries: List of AI-generated summaries
            figure_images: List of (figure_name, png_bytes) tuples
            file_name: Name of the source PDF file

        Raises:
            RuntimeError: If document upload fails
        """
        try:
            logger.info("📤 Building and uploading documents...")

            # Create summary lookup
            summary_map = {s["name"]: s["summary"] for s in architecture_ai_summaries}

            docs = []

            for index, arch in enumerate(extracted_architectures):
                if index >= len(figure_images):
                    logger.warning(f"⚠️ No figure image for architecture '{arch['name']}', skipping...")
                    continue

                figure_filename, png_bytes = figure_images[index]

                # Upload figure to blob storage
                container_client = self.clients.blob_service_client.get_container_client(
                    container=self.clients.output_container_name
                )

                container_client.upload_blob(name=figure_filename, data=png_bytes, overwrite=True)

                blob_url = (
                    f"https://{self.clients.storage_account_name}.blob.core.windows.net/"
                    f"{self.clients.output_container_name}/{figure_filename}"
                )

                logger.debug(f"✅ Uploaded figure: {figure_filename}")

                # Build combined text for embedding
                text = (
                    f"{arch['name']}. "
                    f"Azure services: {arch['azure_services']}. "
                    f"Non‑Azure services: {arch['non_azure_services']}. "
                    f"AI Summary: {summary_map.get(arch['name'], '')}"
                )

                # Generate embedding
                emb = self.clients.aoai_client.embeddings.create(
                    model=self.clients.embedding_deployment,
                    input=[text],
                ).data[0].embedding

                # Build document
                docs.append({
                    "id": str(uuid.uuid4()),
                    "name": arch["name"],
                    "content": text,
                    "content_vector": emb,
                    "architecture_url": blob_url,
                })

            # Upload documents to search index
            if docs:
                upload_result = self.clients.search_client.upload_documents(docs)
                success_count = sum(1 for r in upload_result if r.succeeded)
                logger.info(f"✅ Uploaded {success_count}/{len(docs)} documents to AI Search")

                if success_count < len(docs):
                    failed_count = len(docs) - success_count
                    logger.warning(f"⚠️ {failed_count} document(s) failed to upload")

        except AzureError as e:
            logger.error(f"❌ Azure error uploading documents: {e}")
            raise RuntimeError(f"Document upload failed: {e}")
        except Exception as e:
            logger.error(f"❌ Error uploading documents: {e}")
            raise RuntimeError(f"Document upload failed: {e}")

    def process_pdf(self, file_name: str, pdf_bytes: bytes) -> None:
        """
        Process a single PDF file through the complete pipeline.

        Args:
            file_name: Name of the PDF file
            pdf_bytes: PDF file content as bytes

        Raises:
            RuntimeError: If processing fails
        """
        file_name_path = Path(file_name)
        logger.info(f"📄 Processing PDF: {file_name}")

        try:
            # Step 1: OCR extraction
            section_headings, fig_bounding_boxes, result = self.get_ocr_from_adi_bytes(pdf_bytes)

            # Step 2: Convert to images
            page_images, figure_images = self.pdf_to_pngs_from_bytes(
                pdf_bytes,
                file_name_path,
                fig_bounding_boxes,
                dpi=DEFAULT_DPI
            )

            # Step 3: Extract architecture information
            extracted_architectures = self.architecture_extraction_with_ocr(
                ocr_content=result.content,
                section_headings=section_headings
            )

            # Step 4: Generate AI summaries
            architecture_ai_summaries = self.architecture_ai_summaries_with_images(
                page_images=page_images
            )

            # Step 5: Upload to Search and Blob Storage
            self.build_and_push_docs(
                extracted_architectures=extracted_architectures,
                architecture_ai_summaries=architecture_ai_summaries,
                figure_images=figure_images,
                file_name=file_name_path
            )

            logger.info(f"✅ Successfully processed PDF: {file_name}")

        except Exception as e:
            logger.error(f"❌ Error processing PDF '{file_name}': {e}")
            raise

        finally:
            # Clean up memory
            del result, pdf_bytes, section_headings, fig_bounding_boxes
            del page_images, figure_images, extracted_architectures, architecture_ai_summaries
            gc.collect()


def main():
    """Main entry point for the data ingestion pipeline."""
    try:
        logger.info("🚀 Starting Architecture Document Ingestion Pipeline")
        logger.info("=" * 70)

        # Initialize Azure service clients
        clients = AzureServiceClients()

        # Initialize pipeline
        pipeline = DataPipeline(clients)

        # Create or update search index
        logger.info("\n📋 Step 1: Creating/updating search index...")
        pipeline.create_or_update_search_index()

        # Get recent PDFs from blob storage
        logger.info(f"\n📋 Step 2: Retrieving PDFs from last {DEFAULT_LOOKBACK_HOURS} hours...")
        recent_pdfs = pipeline.get_recent_pdfs_from_blob(hours=DEFAULT_LOOKBACK_HOURS)

        if not recent_pdfs:
            logger.info("ℹ️ No recent PDFs found. Exiting.")
            return

        # Process each PDF
        logger.info(f"\n📋 Step 3: Processing {len(recent_pdfs)} PDF(s)...")
        logger.info("=" * 70)

        for pdf_file in recent_pdfs:
            file_name, pdf_bytes = pdf_file
            pipeline.process_pdf(file_name, pdf_bytes)

        logger.info("\n" + "=" * 70)
        logger.info("✅ Data ingestion pipeline completed successfully!")

    except ValueError as e:
        logger.error(f"❌ Configuration error: {e}")
        logger.error("Please check your environment variables and configuration.")
        sys.exit(1)
    except RuntimeError as e:
        logger.error(f"❌ Pipeline error: {e}")
        sys.exit(1)
    except KeyboardInterrupt:
        logger.warning("\n⚠️ Pipeline interrupted by user")
        sys.exit(130)
    except Exception as e:
        logger.error(f"❌ Unexpected error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
