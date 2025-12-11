import os
import io
import uuid
import fitz
import json
import base64
import gc
import re
import time
import logging
from pydantic import BaseModel
from typing import List, Dict, Any, Tuple, Optional
from dotenv import load_dotenv
from pdf2image import convert_from_path
from datetime import datetime, timedelta
from pathlib import Path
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
from azure.core.credentials import AzureKeyCredential, AccessToken
from azure.identity import ClientSecretCredential
from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient

# Security Constants
MAX_PDF_SIZE_MB = 50
MAX_PAGES_PER_PDF = 100
MAX_OCR_LENGTH = 500_000  # characters
MAX_IMAGE_SIZE_MB = 5
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 2

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Set up paths
script_dir = Path.cwd()

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

# Validate required environment variables
def validate_env_var(var_name: str) -> str:
    """Validate that an environment variable exists and is not empty."""
    value = os.environ.get(var_name)
    if not value:
        raise ValueError(f"Required environment variable '{var_name}' is not set or is empty")
    return value

# Configure service connections with validation
endpoint = validate_env_var("Azure_Document_Intelligence_Endpoint")
key = validate_env_var("Azure_Document_Intelligence_Key")
adi_client = DocumentIntelligenceClient(endpoint, AzureKeyCredential(key))

aoai_endpoint = validate_env_var("AZURE_OPENAI_ENDPOINT")
aoai_deployment = "gpt-4o-2"
api_version = "2024-12-01-preview"

# Try managed identity first, fall back to key-based auth
try:
    credential = DefaultAzureCredential()
    # Test the credential
    from azure.core.credentials import get_bearer_token_provider
    token_provider = get_bearer_token_provider(
        credential,
        "https://cognitiveservices.azure.com/.default"
    )
    aoai_client = AzureOpenAI(
        azure_ad_token_provider=token_provider,
        azure_endpoint=aoai_endpoint,
        api_version=api_version,
    )
    logger.info("Using managed identity for Azure OpenAI authentication")
except Exception as e:
    logger.warning(f"Managed identity failed, falling back to key-based auth: {e}")
    aoai_key = validate_env_var("AZURE_OPENAI_KEY")
    aoai_client = AzureOpenAI(
        api_key=aoai_key,
        azure_endpoint=aoai_endpoint,
        api_version=api_version,
    )

search_endpoint = validate_env_var("AZURE_AI_SEARCH_ENDPOINT")
search_admin_key = validate_env_var("AZURE_AI_SEARCH_KEY")
index_name = validate_env_var("AZURE_AI_SEARCH_INDEX_NAME")
embedding_deployment = validate_env_var("Azure_OpenAI_Embedding_Deployment_Name")
vector_config = "arch-hnsw"
azure_openai_embedding_dimensions = 3072

# Validate embedding model dimensions
def validate_embedding_dimensions(client, deployment_name: str, expected_dims: int) -> bool:
    """Validate that the embedding model produces vectors of expected dimensions."""
    try:
        test_embedding = client.embeddings.create(
            model=deployment_name,
            input=["test"],
        ).data[0].embedding
        actual_dims = len(test_embedding)
        if actual_dims != expected_dims:
            raise ValueError(f"Embedding model produces {actual_dims} dimensions, expected {expected_dims}")
        logger.info(f"Embedding model validated: {deployment_name} ({actual_dims} dimensions)")
        return True
    except Exception as e:
        logger.error(f"Failed to validate embedding model: {e}")
        raise

cred = AzureKeyCredential(search_admin_key)
index_client = SearchIndexClient(search_endpoint, cred)

# Azure Storage account details
storage_account_name = validate_env_var("Azure_Blob_Storage_Account_Name")
output_container_name = validate_env_var("Azure_Blob_output_container_name")
input_container_name = validate_env_var("Azure_Blob_input_container_name")

blob_connection_string = validate_env_var("Azure_blob_connection")

blob_service_client = BlobServiceClient.from_connection_string(blob_connection_string)

architecture_extraction_system_prompt = """
You are provided with the OCR content and Section Headings of a PDF containing software architecture diagrams. Your job is to use the Sections Headings of the PDF to identify 
all the different services being used in the architecture diagrams. In the full page ocr content, the section heading for an architecture diagram will always
be followed by the architecture diagram which will contain the different services being used in a particular workflow. 
Use the section headings to identify the beginning of each diagram in the full ocr content. Not all section headings will be for architecture diagrams and some will be for  supplemental content. 
Only extract the service names from the contents of each architecture diagram and ignore any content used to describe the workflow.
Split the service names between Azure and non-Azure services. 
Note: Azure Cloud is not a service, it is a cloud platform. Do not include it in the list of services.

Output Format: Must strictly adhere to the json schema. 
"""

system_prompt_arch_summary = """
You will receive an image that contains one or more software‑architecture diagrams.
Your tasks:
1. Detect every architecture diagram in the image (usually separated by a visible title).
2. For each diagram, produce an AI summary that includes:
   • Architecture Name (exact title text you see).
   • Detailed explaination of the workflow of the architecture diagram. 

Format:
Architecture Name: <title>
Summary: <detailed explaination>

Return the summaries in the order the diagrams appear (top‑to‑bottom, left‑to‑right).
If no diagram or services are detected, reply “No architecture diagram recognized”.
"""

class ArchitecutreSchema(BaseModel):
    name: str
    azure_services: str
    non_azure_services: str

class ArchitectureExtraction(BaseModel):
    extracted_architectures: List[ArchitecutreSchema]


class ArchitecutreImagesSchema(BaseModel):
    name: str
    summary: str

class ArchitectureAISummaries(BaseModel):
    extracted_architecture_summaries: List[ArchitecutreImagesSchema]


# Security validation functions
def sanitize_filename(name: str) -> str:
    """
    Sanitize filename to prevent path traversal attacks.
    Only keeps alphanumeric characters, underscores, hyphens, and dots.
    """
    # Get just the filename without any path components
    safe_name = Path(name).name
    # Replace any characters that aren't alphanumeric, underscore, hyphen, or dot
    safe_name = re.sub(r'[^\w\-.]', '_', safe_name)
    return safe_name


def validate_pdf(pdf_bytes: bytes, filename: str) -> None:
    """
    Validate PDF file for security and resource constraints.
    Raises ValueError if validation fails.
    """
    # Check file size
    size_mb = len(pdf_bytes) / (1024 * 1024)
    if size_mb > MAX_PDF_SIZE_MB:
        raise ValueError(f"PDF '{filename}' exceeds size limit: {size_mb:.2f}MB > {MAX_PDF_SIZE_MB}MB")

    # Validate PDF magic bytes
    if not pdf_bytes.startswith(b'%PDF'):
        raise ValueError(f"Invalid PDF format for '{filename}': missing PDF signature")

    # Check page count
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        page_count = len(doc)
        doc.close()

        if page_count > MAX_PAGES_PER_PDF:
            raise ValueError(f"PDF '{filename}' exceeds page limit: {page_count} > {MAX_PAGES_PER_PDF}")

        logger.info(f"PDF validation passed: {filename} ({size_mb:.2f}MB, {page_count} pages)")
    except Exception as e:
        raise ValueError(f"Failed to validate PDF '{filename}': {str(e)}")


def validate_ocr_content(content: str, filename: str) -> str:
    """
    Validate and truncate OCR content to prevent resource exhaustion.
    """
    if len(content) > MAX_OCR_LENGTH:
        logger.warning(f"OCR content for '{filename}' exceeds limit, truncating from {len(content)} to {MAX_OCR_LENGTH} characters")
        content = content[:MAX_OCR_LENGTH]
    return content


def validate_image_size(image_bytes: bytes, filename: str) -> None:
    """
    Validate image size before processing.
    """
    size_mb = len(image_bytes) / (1024 * 1024)
    if size_mb > MAX_IMAGE_SIZE_MB:
        raise ValueError(f"Image '{filename}' exceeds size limit: {size_mb:.2f}MB > {MAX_IMAGE_SIZE_MB}MB")


def retry_with_backoff(func, *args, max_retries=MAX_RETRIES, delay=RETRY_DELAY_SECONDS, **kwargs):
    """
    Retry a function with exponential backoff.
    """
    for attempt in range(max_retries):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            if attempt == max_retries - 1:
                logger.error(f"Failed after {max_retries} attempts: {e}")
                raise
            wait_time = delay * (2 ** attempt)
            logger.warning(f"Attempt {attempt + 1} failed: {e}. Retrying in {wait_time}s...")
            time.sleep(wait_time)


def create_or_update_search_index() -> None:

    try: 
        index_client.get_index(index_name)
        print(f"Index {index_name} already exists")
    except:
        print(f"Creating index {index_name}")

        fields = [
            SimpleField(name="id", type=SearchFieldDataType.String, key=True),
            SimpleField(name="name", type=SearchFieldDataType.String, searchable=True, filterable=True),
            SimpleField(name="architecture_url", type=SearchFieldDataType.String, searchable=True, filterable=True),
            SearchableField(name="content", type=SearchFieldDataType.String),
            SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            searchable=True,
            vector_search_dimensions=3072,
            vector_search_profile_name="myHnswProfile"
        )]

        vector_search = VectorSearch(
        algorithms=[
            HnswAlgorithmConfiguration(
                name="myHnsw"
            )
        ],
        profiles=[
            VectorSearchProfile(
                name="myHnswProfile",
                algorithm_configuration_name="myHnsw",
            )
        ])
        
        semantic_config = SemanticConfiguration(
        name="my-semantic-config",
        prioritized_fields=SemanticPrioritizedFields(
            title_field=SemanticField(field_name="name"),
            content_fields=[SemanticField(field_name="content")]
        ))

        semantic_search = SemanticSearch(configurations=[semantic_config])
        index = SearchIndex(name=index_name, fields=fields, vector_search=vector_search, semantic_search=semantic_search)
        index_result = index_client.create_or_update_index(index)
        print(f'{index_result.name} created')


def get_recent_pdfs_from_blob(container_client, hours=24):
    """
    Get PDFs from blob storage that were updated in the last specified hours.

    Args:
        container_client: Azure blob container client
        hours: Number of hours to look back (default 24)

    Returns:
        List of tuples containing (sanitized_blob_name, blob_data)
    """
    cutoff_time = datetime.now() - timedelta(hours=hours)
    recent_pdfs = []

    try:
        # List all blobs in the container
        blobs = container_client.list_blobs(include=['metadata'])

        for blob in blobs:
            # Check if it's a PDF file and was modified recently
            if (blob.name.lower().endswith('.pdf') and blob.last_modified.replace(tzinfo=None) > cutoff_time):

                try:
                    logger.info(f"Found recent PDF: {blob.name} (modified: {blob.last_modified})")

                    # Download the blob data
                    blob_client = container_client.get_blob_client(blob.name)
                    blob_data = blob_client.download_blob().readall()

                    # Sanitize filename to prevent path traversal
                    safe_name = sanitize_filename(blob.name)

                    # Validate PDF before adding to list
                    validate_pdf(blob_data, safe_name)

                    recent_pdfs.append((safe_name, blob_data))

                except ValueError as ve:
                    logger.error(f"Skipping invalid PDF '{blob.name}': {ve}")
                    continue
                except Exception as e:
                    logger.error(f"Error downloading blob '{blob.name}': {e}")
                    continue

    except Exception as e:
        logger.error(f"Error listing blobs from container: {e}")
        raise

    return recent_pdfs

def get_ocr_from_adi_bytes(pdf_bytes: bytes):
    
    poller = adi_client.begin_analyze_document(
       "prebuilt-layout",
        body=pdf_bytes)

    result = poller.result()

    section_headings = []
    for paragraph in result.paragraphs:
        if getattr(paragraph, "role", None) == "sectionHeading":
            section_headings.append(paragraph.content)

    section_heading_text = "\n".join(section_headings) 

    fig_bounding_boxes = []
    for fig in (getattr(result, "figures", None) or []):
        caption = getattr(fig, "caption", None)
        bounding_box = fig["boundingRegions"][0]
        fig_bounding_boxes.append(bounding_box)
        if caption and getattr(caption, "content", None):
            section_headings.append(caption.content)

    return section_headings, fig_bounding_boxes, result


def _to_points(poly) -> list[fitz.Point]:
    """
    Accepts either a flat list [x1,y1,x2,y2,x3,y3,x4,y4] or
    a list of 4 (x,y) tuples and returns a list[fitz.Point].
    """
    if isinstance(poly, (list, tuple)) and len(poly) == 8 and all(isinstance(v, (int, float)) for v in poly):
        # flatten → pairs
        poly = list(zip(poly[0::2], poly[1::2]))
    if len(poly) != 4:
        raise ValueError("polygon must contain four points")
    
    return [fitz.Point(x * 72, y * 72) for x, y in poly]


def pdf_to_figures(pdf_bytes: bytes, file_name: Path, fig_bounding_boxes: List, dpi: int = 300) -> None:
    """
    Extract figures from each page of the pdf and save them in the specified directory.
    """
    doc  = fitz.open(stream=pdf_bytes, filetype="pdf")
    zoom = dpi / 72.0                       
    mat  = fitz.Matrix(zoom, zoom)

    figure_images = []

    for fig_idx,fig_bounding_box in enumerate(fig_bounding_boxes):
        quad = _to_points(fig_bounding_box["polygon"])
        page = doc[fig_bounding_box["pageNumber"]-1]
        xs, ys = zip(*quad)
        bbox = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
        zoom = dpi / 72.0
        mat  = fitz.Matrix(zoom, zoom)
        pix  = page.get_pixmap(matrix=mat, clip=bbox, alpha=False)
        out_fig_name = f"{file_name.stem}_{fig_idx:03}.png"
        figure_images.append((out_fig_name, pix.tobytes("png")))
    doc.close()

    return figure_images


def pdf_to_pngs_from_bytes(pdf_bytes: bytes, file_name: Path, fig_bounding_boxes: List, dpi: int = 300) -> None:

    doc  = fitz.open(stream=pdf_bytes, filetype="pdf")
    zoom = dpi / 72.0                       
    mat  = fitz.Matrix(zoom, zoom)
    
    page_images = []

    for page_idx in range(len(doc)):
        page = doc[page_idx]
        pix = doc.load_page(page_idx).get_pixmap(matrix=mat, alpha=False)
        png_bytes = pix.tobytes("png")
        output_page_name = f"{file_name.stem}_{page_idx:03}.png"
        page_images.append((output_page_name, png_bytes))
    
    figure_images = pdf_to_figures(pdf_bytes, file_name, fig_bounding_boxes, dpi=dpi)
    doc.close()

    return page_images, figure_images


def architecture_extraction_with_ocr(ocr_content: str, section_headings: str, architecture_extraction_system_prompt: str, filename: str = "unknown"):
    """
    Extract architecture information from the OCR content and section headings.
    Includes validation and retry logic.
    """
    # Validate and truncate OCR content
    ocr_content = validate_ocr_content(ocr_content, filename)

    user_message = (
        "Section Headings of PDF:\n"
        f"{section_headings}\n\n"
        "Full OCR Content:\n"
        f"{ocr_content}"
    )

    extracted_architectures = []

    def make_extraction_request():
        response = aoai_client.beta.chat.completions.parse(
            model=aoai_deployment,
            messages=[
                {"role": "system", "content": architecture_extraction_system_prompt},
                {"role": "user", "content": user_message},
            ],
            temperature=0.2,
            max_tokens=2500,
            response_format=ArchitectureExtraction
        )
        return json.loads(response.choices[0].message.content)

    # Use retry logic for API calls
    response = retry_with_backoff(make_extraction_request)
    extracted_architectures.extend(response["extracted_architectures"])
    return extracted_architectures


def architecture_ai_summaries_with_images(page_images: List[Tuple[str, bytes]], system_prompt_arch_summary: str):
    """
    Generate AI summaries from architecture diagram images.
    Includes validation and retry logic.
    """
    architecture_ai_summaries = []

    for (image_name, png_bytes) in page_images:
        try:
            # Validate image size before processing
            validate_image_size(png_bytes, image_name)

            image_base64 = base64.b64encode(png_bytes).decode("utf-8")

            messages = [
                {"role": "system", "content": system_prompt_arch_summary},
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

            def make_summary_request():
                response = aoai_client.beta.chat.completions.parse(
                    model=aoai_deployment,
                    messages=messages,
                    temperature=0.2,
                    max_tokens=2500,
                    response_format=ArchitectureAISummaries
                )
                return json.loads(response.choices[0].message.content)

            # Use retry logic for API calls
            reply = retry_with_backoff(make_summary_request)
            architecture_ai_summaries.extend(reply["extracted_architecture_summaries"])

        except ValueError as ve:
            logger.error(f"Skipping image '{image_name}': {ve}")
            continue
        except Exception as e:
            logger.error(f"Error processing image '{image_name}': {e}")
            continue

    return architecture_ai_summaries


def build_and_push_docs(extracted_architectures: List[dict], architecture_ai_summaries: List[dict], figure_images: List[Tuple[str, bytes]], file_name: Path) -> None:
    """
    Build and upload documents to Azure AI Search with blob storage integration.
    Includes retry logic and proper error handling.
    """
    summary_map = {s["name"]: s["summary"] for s in architecture_ai_summaries}
    docs = []

    container_client = blob_service_client.get_container_client(container=output_container_name)

    for index, arch in enumerate(extracted_architectures):
        try:
            if index >= len(figure_images):
                logger.warning(f"No figure image found for architecture '{arch['name']}' at index {index}")
                continue

            figure_filename, png_bytes = figure_images[index]

            # Upload blob with retry logic
            def upload_blob():
                container_client.upload_blob(name=figure_filename, data=png_bytes, overwrite=True)
                blob_client = container_client.get_blob_client(figure_filename)
                return blob_client.url

            blob_url = retry_with_backoff(upload_blob)
            logger.info(f"Blob uploaded successfully: {blob_url}")

            text = (
                f"{arch['name']}. "
                f"Azure services: {arch['azure_services']}. "
                f"Non‑Azure services: {arch['non_azure_services']}. "
                f"AI Summary: {summary_map.get(arch['name'], '')}"
            )

            # Generate embedding with retry logic
            def create_embedding():
                return aoai_client.embeddings.create(
                    model=embedding_deployment,
                    input=[text],
                ).data[0].embedding

            emb = retry_with_backoff(create_embedding)

            docs.append(
                {
                    "id": str(uuid.uuid4()),
                    "name": arch["name"],
                    "content": text,
                    "content_vector": emb,
                    "architecture_url": blob_url,
                }
            )

        except Exception as e:
            logger.error(f"Error processing architecture '{arch.get('name', 'unknown')}': {e}")
            continue

    if not docs:
        logger.warning("No documents to upload to Azure AI Search")
        return

    # Upload documents to search with retry logic
    def upload_search_docs():
        search_client = SearchClient(search_endpoint, index_name, cred)
        return search_client.upload_documents(docs)

    upload_result = retry_with_backoff(upload_search_docs)
    success = all(r.succeeded for r in upload_result)
    if success:
        logger.info(f"Successfully uploaded {len(docs)} documents to Azure AI Search")
    else:
        failed = [r for r in upload_result if not r.succeeded]
        logger.error(f"Failed to upload {len(failed)} documents to Azure AI Search")
        for result in failed:
            logger.error(f"Failed document: {result.key} - {result.error_message}")

if __name__ == "__main__":
    try:
        logger.info("=== Starting Architecture Recommender Data Pipeline ===")

        # Validate embedding model
        logger.info("Validating embedding model dimensions...")
        validate_embedding_dimensions(aoai_client, embedding_deployment, azure_openai_embedding_dimensions)

        # Create or update search index
        logger.info("Creating or updating search index...")
        create_or_update_search_index()

        # Get recent PDFs from blob storage
        container_client = blob_service_client.get_container_client(input_container_name)
        logger.info("Checking for recent PDFs in blob storage...")
        recent_pdfs = get_recent_pdfs_from_blob(container_client, hours=24)

        if recent_pdfs:
            logger.info(f"Found {len(recent_pdfs)} recent PDF(s) to process")
        else:
            logger.info("No recent PDFs found in blob storage")
            exit(0)

        logger.info("Beginning data pipeline processing...")

        processed_count = 0
        failed_count = 0

        for pdf_file in recent_pdfs:
            file_name, pdf_bytes = pdf_file

            if not file_name.endswith(".pdf"):
                logger.warning(f"Skipping non-PDF file: {file_name}")
                continue

            file_name = Path(file_name)
            logger.info(f"{'='*60}")
            logger.info(f"Processing PDF: {str(file_name)}")

            try:
                # Extract OCR and figure bounding boxes
                logger.info(f"Extracting OCR content from {file_name}...")
                section_headings, fig_bounding_boxes, result = get_ocr_from_adi_bytes(pdf_bytes)

                # Convert PDF pages to images
                logger.info(f"Converting PDF pages to images...")
                page_images, figure_images = pdf_to_pngs_from_bytes(pdf_bytes, file_name, fig_bounding_boxes, dpi=300)

                # Extract architecture information
                logger.info(f"Extracting architecture information...")
                extracted_architectures = architecture_extraction_with_ocr(
                    ocr_content=result.content,
                    section_headings=section_headings,
                    architecture_extraction_system_prompt=architecture_extraction_system_prompt,
                    filename=str(file_name)
                )

                if not extracted_architectures:
                    logger.warning(f"No architectures extracted from {file_name}")
                    continue

                logger.info(f"Extracted {len(extracted_architectures)} architecture(s)")

                # Generate AI summaries for images
                logger.info(f"Generating AI summaries for architecture diagrams...")
                architecture_ai_summaries = architecture_ai_summaries_with_images(
                    page_images=page_images,
                    system_prompt_arch_summary=system_prompt_arch_summary
                )

                if not architecture_ai_summaries:
                    logger.warning(f"No AI summaries generated for {file_name}")
                    continue

                logger.info(f"Generated {len(architecture_ai_summaries)} AI summary/summaries")

                # Build and push documents to Azure AI Search
                logger.info(f"Building and pushing documents to Azure AI Search...")
                build_and_push_docs(
                    extracted_architectures=extracted_architectures,
                    architecture_ai_summaries=architecture_ai_summaries,
                    figure_images=figure_images,
                    file_name=file_name
                )

                processed_count += 1
                logger.info(f"Successfully processed PDF: {str(file_name)}")

            except Exception as e:
                failed_count += 1
                logger.error(f"Failed to process PDF '{str(file_name)}': {e}", exc_info=True)

            finally:
                # Clean up memory
                try:
                    del result, pdf_bytes, section_headings, fig_bounding_boxes, page_images, figure_images, extracted_architectures, architecture_ai_summaries
                except:
                    pass
                gc.collect()

        logger.info(f"{'='*60}")
        logger.info(f"=== Pipeline Complete ===")
        logger.info(f"Successfully processed: {processed_count}/{len(recent_pdfs)}")
        logger.info(f"Failed: {failed_count}/{len(recent_pdfs)}")

    except Exception as e:
        logger.critical(f"Pipeline failed with critical error: {e}", exc_info=True)
        exit(1)

        