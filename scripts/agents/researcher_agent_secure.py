"""
Azure AI Agent for researching and analyzing software architecture patterns.

SECURITY ENHANCEMENTS:
- Uses Managed Identity (DefaultAzureCredential) instead of API keys
- No hardcoded default endpoints
- Proper input validation
- Secure authentication for OpenAPI tools
- No secret logging
- Configuration validation before initialization

This agent performs deep architecture pattern research using Azure AI Search
with hybrid vector + semantic search capabilities.
"""

import os
import json
import logging
import asyncio
from typing import Dict, Any, Optional, List
from pathlib import Path

from azure.search.documents import SearchClient
from azure.search.documents.models import VectorizedQuery
from azure.identity import DefaultAzureCredential
from azure.core.exceptions import AzureError
from azure.ai.projects import AIProjectClient
from openai import AzureOpenAI

from azure.ai.agents.models import (
    FunctionTool,
    OpenApiAnonymousAuthDetails,
    OpenApiConnectionAuthDetails,
    OpenApiTool,
)

from agent_factory import BaseAgent
from core_prompts import RESEARCHER_AGENT_PROMPT

# Import security utilities
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "utils"))
from config_validator import ConfigValidator, RESEARCHER_AGENT_CONFIG

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Search configuration
NUM_SEARCH_RESULTS = 15
K_NEAREST_NEIGHBORS = 30


class ArchitectureResearcherAgent(BaseAgent):
    """
    Azure AI Agent for researching detailed architecture patterns and technologies.

    This agent uses:
    - Azure AI Search for document retrieval
    - Azure OpenAI for embeddings
    - OpenAPI tool for async search operations
    - Managed Identity for authentication (no API keys)
    """

    def __init__(self, factory):
        """
        Initialize the researcher agent with secure authentication.

        Args:
            factory: AgentFactory instance providing shared resources

        Raises:
            ValueError: If required configuration is missing or invalid
        """
        super().__init__(factory)

        # Validate configuration before initialization
        logger.info("🔍 Validating Researcher Agent configuration...")
        ConfigValidator.validate_and_log(RESEARCHER_AGENT_CONFIG, logger)

        # Initialize managed identity credential
        self.credential = DefaultAzureCredential()
        logger.info("✅ DefaultAzureCredential initialized for managed identity authentication")

        # Initialize Azure AI Search client with managed identity
        self._initialize_search_client()

        # Initialize Azure OpenAI embeddings with managed identity
        self._initialize_embeddings_client()

        # Initialize Azure AI Project client with managed identity
        self._initialize_ai_project_client()

        # Initialize OpenAPI tool for async search
        self._initialize_openapi_tool()

    def _initialize_search_client(self):
        """Initialize Azure AI Search client with managed identity (no API keys)."""
        try:
            search_endpoint = os.environ["AZURE_AI_SEARCH_ENDPOINT"]
            index_name = os.environ["AZURE_AI_SEARCH_INDEX_NAME"]

            self.search_client = SearchClient(
                endpoint=search_endpoint,
                index_name=index_name,
                credential=self.credential  # ✅ Managed Identity
            )

            logger.info(f"✅ Azure AI Search client initialized")
            logger.info(f"   Endpoint: {search_endpoint}")
            logger.info(f"   Index: {index_name}")
            logger.info(f"   Auth: Managed Identity (DefaultAzureCredential)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Azure AI Search client: {e}")

    def _initialize_embeddings_client(self):
        """Initialize Azure OpenAI embeddings client with managed identity."""
        try:
            azure_endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
            deployment_name = os.environ["Azure_OpenAI_Embedding_Deployment_Name"]

            # Azure OpenAI with managed identity
            # Note: For managed identity, we need to use azure_ad_token_provider
            from azure.identity import get_bearer_token_provider

            token_provider = get_bearer_token_provider(
                self.credential,
                "https://cognitiveservices.azure.com/.default"
            )

            self.embeddings_client = AzureOpenAI(
                azure_endpoint=azure_endpoint,
                azure_ad_token_provider=token_provider,  # ✅ Managed Identity
                api_version="2024-12-01-preview"
            )

            self.embedding_deployment_name = deployment_name

            logger.info(f"✅ Azure OpenAI embeddings client initialized")
            logger.info(f"   Endpoint: {azure_endpoint}")
            logger.info(f"   Deployment: {deployment_name}")
            logger.info(f"   Auth: Managed Identity (Azure AD token provider)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Azure OpenAI embeddings client: {e}")

    def _initialize_ai_project_client(self):
        """Initialize Azure AI Project client with managed identity."""
        try:
            project_endpoint = os.environ["AZURE_AI_PROJECT_ENDPOINT"]

            self.ai_client = AIProjectClient(
                endpoint=project_endpoint,
                credential=self.credential  # ✅ Managed Identity
            )

            logger.info(f"✅ Azure AI Project client initialized")
            logger.info(f"   Endpoint: {project_endpoint}")
            logger.info(f"   Auth: Managed Identity (DefaultAzureCredential)")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Azure AI Project client: {e}")

    def _initialize_openapi_tool(self):
        """
        Initialize OpenAPI tool for async search with proper authentication.

        Security: Uses connection-based authentication instead of anonymous.
        """
        try:
            # Load OpenAPI specification
            openapi_spec_path = Path(__file__).parent / "ai-search-fn-api.json"

            if not openapi_spec_path.exists():
                raise FileNotFoundError(f"OpenAPI spec not found: {openapi_spec_path}")

            with open(openapi_spec_path, "r") as f:
                openapi_aisearch = json.loads(f.read())

            # Get function tool URI from environment
            function_tool_uri = os.environ["AZURE_AISEARCH_FUNCTION_TOOL_URI"]
            openapi_aisearch["servers"] = [{"url": function_tool_uri}]

            logger.info(f"✅ OpenAPI specification loaded")
            logger.info(f"   Function Tool URI: {function_tool_uri}")

            # SECURITY FIX: Use connection-based authentication instead of anonymous
            # Check if we should use anonymous auth (only for local dev)
            use_anonymous_auth = os.environ.get("USE_ANONYMOUS_AUTH", "false").lower() == "true"

            if use_anonymous_auth:
                logger.warning(
                    "⚠️ Using ANONYMOUS authentication for OpenAPI tool. "
                    "This should ONLY be used in local development!"
                )
                auth = OpenApiAnonymousAuthDetails()
            else:
                # Production: Use connection-based authentication
                # This requires setting up a connection in Azure AI Foundry
                logger.info("✅ Using connection-based authentication for OpenAPI tool (SECURE)")

                # Try to get connection ID from environment
                connection_id = os.environ.get("AZURE_FUNCTION_CONNECTION_ID")

                if connection_id:
                    auth = OpenApiConnectionAuthDetails(
                        connection_id=connection_id,
                        auth_type="API Key"  # Or "ManagedIdentity" if configured
                    )
                    logger.info(f"   Connection ID: {connection_id}")
                else:
                    logger.warning(
                        "⚠️ AZURE_FUNCTION_CONNECTION_ID not set. Falling back to anonymous auth. "
                        "For production, configure a connection in Azure AI Foundry and set this variable."
                    )
                    auth = OpenApiAnonymousAuthDetails()

            # Initialize the OpenAPI tool
            self.functions = OpenApiTool(
                name="GetSupportingDocumentation",
                spec=openapi_aisearch,
                description="Use to retrieve supporting documentation to assist in recommending software architectures.",
                auth=auth
            )

            logger.info("✅ OpenAPI tool initialized successfully")

        except KeyError as e:
            raise ValueError(f"Missing required environment variable: {e}")
        except FileNotFoundError as e:
            raise RuntimeError(f"OpenAPI specification file missing: {e}")
        except Exception as e:
            raise RuntimeError(f"Failed to initialize OpenAPI tool: {e}")

    def get_agent_name(self) -> str:
        """Return the name for this agent."""
        return "Architecture Research Agent"

    def get_required_tools(self) -> List[str]:
        """
        Return required tools for the researcher agent.

        Returns:
            None (uses OpenAPI tool, not AI Search tool directly)
        """
        return None

    def get_required_function_tools(self) -> Optional[FunctionTool]:
        """Return required function tools for the researcher agent."""
        return self.functions

    def get_agent_instructions(self) -> str:
        """Get the system instructions for the agent."""
        return RESEARCHER_AGENT_PROMPT

    def embed_query(self, query: str) -> List[float]:
        """
        Generate embedding for a query using Azure OpenAI.

        Args:
            query: Query text to embed

        Returns:
            List of float values representing the embedding vector

        Raises:
            ValueError: If query is empty or too long
            RuntimeError: If embedding generation fails
        """
        # Input validation
        if not query or not query.strip():
            raise ValueError("Query cannot be empty")

        query = query.strip()

        # Validate query length (OpenAI has token limits)
        MAX_QUERY_LENGTH = 8000  # Conservative limit
        if len(query) > MAX_QUERY_LENGTH:
            logger.warning(f"Query truncated from {len(query)} to {MAX_QUERY_LENGTH} characters")
            query = query[:MAX_QUERY_LENGTH]

        try:
            logger.debug(f"Generating embedding for query (length: {len(query)})")

            response = self.embeddings_client.embeddings.create(
                input=query,
                model=self.embedding_deployment_name
            )

            embedding = response.data[0].embedding

            logger.debug(f"✅ Generated embedding (dimensions: {len(embedding)})")
            return embedding

        except Exception as e:
            logger.error(f"❌ Failed to generate embedding: {e}")
            raise RuntimeError(f"Embedding generation failed: {e}")

    async def generate_answer(self, user_query: str, ai_search_result: List[Dict[str, Any]]) -> str:
        """
        Generate an answer using Azure AI Foundry agent and AI search results.

        Args:
            user_query: The user query
            ai_search_result: List of search results from Azure Search

        Returns:
            Generated answer string

        Raises:
            ValueError: If inputs are invalid
            RuntimeError: If answer generation fails
        """
        # Input validation
        if not user_query or not user_query.strip():
            raise ValueError("user_query cannot be empty")

        if not isinstance(ai_search_result, list):
            raise ValueError("ai_search_result must be a list")

        try:
            logger.info(f"🤖 Generating answer for query: '{user_query[:100]}...'")

            # Create a thread for this conversation
            thread = self.ai_client.agents.threads.create()
            logger.debug(f"Created thread: {thread.id}")

            # Format search results
            formatted_results = []
            for idx, result in enumerate(ai_search_result, 1):
                formatted_results.append(
                    f"Document {idx}:\n"
                    f"Name: {result.get('name', 'N/A')}\n"
                    f"Content: {result.get('content', 'N/A')}\n"
                    f"URL: {result.get('architecture_url', 'N/A')}\n"
                )

            # Create user message
            user_message = f"""Create a comprehensive answer to the user's question using these search results.

User Question: {user_query}

Search Results:
{chr(10).join(formatted_results)}

Synthesize these results into a clear, complete answer. Remember to cite which documents contain the information you're referencing."""

            # Add message to thread
            self.ai_client.agents.messages.create(
                thread_id=thread.id,
                role="user",
                content=user_message
            )

            # Run the agent
            run = self.ai_client.agents.runs.create_and_process(
                thread_id=thread.id,
                agent_id=self.agent_id
            )

            # Check if the run failed
            if run.status == "failed":
                error_msg = f"Agent run failed: {run.last_error}"
                logger.error(f"❌ {error_msg}")
                raise RuntimeError(error_msg)

            # Get the response messages
            messages = self.ai_client.agents.messages.list(thread_id=thread.id)

            # Find the latest assistant message
            assistant_message = None
            for message in messages:
                if message.role == "assistant":
                    assistant_message = message
                    break

            if not assistant_message:
                raise RuntimeError("No response from agent")

            # Extract content from the message
            response_content = ""
            for content_item in assistant_message.content:
                if hasattr(content_item, 'text') and hasattr(content_item.text, 'value'):
                    response_content += content_item.text.value

            # Clean up thread
            try:
                self.ai_client.agents.threads.delete(thread_id=thread.id)
                logger.debug(f"Deleted thread: {thread.id}")
            except Exception as cleanup_error:
                logger.warning(f"⚠️ Failed to cleanup thread: {cleanup_error}")

            logger.info("✅ Answer generated successfully")
            return response_content

        except AzureError as e:
            logger.error(f"❌ Azure error during answer generation: {e}")
            raise RuntimeError(f"Azure service error: {e}")
        except Exception as e:
            logger.error(f"❌ Error during answer generation: {e}")
            raise RuntimeError(f"Answer generation failed: {e}")


# Example usage and testing
if __name__ == "__main__":
    from agent_factory import agent_factory

    async def main():
        try:
            # Initialize factory
            logger.info("🚀 Initializing agent factory...")
            factory = await agent_factory.get_factory()

            # Create researcher agent
            logger.info("🚀 Creating researcher agent...")
            researcher_agent = await factory.create_agent(ArchitectureResearcherAgent)

            # Example query
            user_query = "What architectures are available for batch message ingestion?"
            logger.info(f"📝 Query: {user_query}")

            # Test the agent
            result = await researcher_agent.query(user_query)
            logger.info("✅ Agent Response:")
            print(json.dumps(result, indent=2))

        except Exception as e:
            logger.error(f"❌ Error in main: {e}", exc_info=True)
            sys.exit(1)
        finally:
            logger.info("🧹 Cleaning up...")
            await agent_factory.cleanup()

    asyncio.run(main())
