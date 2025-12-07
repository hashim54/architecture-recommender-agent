# Security Migration Guide

This guide explains the security improvements made to the Architecture Recommender Agent and provides step-by-step instructions for migrating to the secure implementation.

## 📋 Table of Contents

1. [Security Improvements Overview](#security-improvements-overview)
2. [Prerequisites](#prerequisites)
3. [Azure RBAC Configuration](#azure-rbac-configuration)
4. [Environment Variable Changes](#environment-variable-changes)
5. [Code Migration Steps](#code-migration-steps)
6. [Testing the Migration](#testing-the-migration)
7. [Troubleshooting](#troubleshooting)

---

## 🔒 Security Improvements Overview

### What Changed?

| Component | Before (Insecure) | After (Secure) |
|-----------|-------------------|----------------|
| **Authentication** | API keys in environment variables | Managed Identity (DefaultAzureCredential) |
| **Azure OpenAI** | `api_key=os.environ["AZURE_OPENAI_KEY"]` | `azure_ad_token_provider` with managed identity |
| **Azure AI Search** | `AzureKeyCredential(api_key)` | `DefaultAzureCredential()` |
| **Document Intelligence** | `AzureKeyCredential(api_key)` | `DefaultAzureCredential()` |
| **Blob Storage** | Connection string with account key | Managed identity with account URL |
| **Secrets Management** | Environment variables only | Azure Key Vault + fallback to env vars |
| **Configuration** | Hardcoded defaults, no validation | Strict validation, no defaults for endpoints |
| **Logging** | API keys logged to console | No secrets in logs |

### Security Vulnerabilities Fixed

✅ **CRITICAL**: Removed API key logging (ai_search_logic.py:33)
✅ **CRITICAL**: Migrated all services to Managed Identity
✅ **CRITICAL**: Fixed configuration bug (config.py:25)
✅ **HIGH**: Removed blob storage connection strings
✅ **HIGH**: Removed hardcoded test endpoints
✅ **MEDIUM**: Added input validation
✅ **MEDIUM**: Added configuration validation

---

## 📦 Prerequisites

### 1. Install Required Azure CLI Extensions

```bash
# Install Azure CLI (if not already installed)
# https://learn.microsoft.com/en-us/cli/azure/install-azure-cli

# Login to Azure
az login

# Set your subscription
az account set --subscription "<your-subscription-id>"
```

### 2. Enable System-Assigned Managed Identity

#### For App Service (Teams Bot):
```bash
az webapp identity assign \
  --name <your-webapp-name> \
  --resource-group <your-resource-group>
```

#### For Function App (RAG Tool):
```bash
az functionapp identity assign \
  --name <your-function-app-name> \
  --resource-group <your-resource-group>
```

#### Get the Principal IDs (you'll need these):
```bash
# Get App Service principal ID
WEBAPP_PRINCIPAL_ID=$(az webapp identity show \
  --name <your-webapp-name> \
  --resource-group <your-resource-group> \
  --query principalId -o tsv)

echo "App Service Principal ID: $WEBAPP_PRINCIPAL_ID"

# Get Function App principal ID
FUNCTION_PRINCIPAL_ID=$(az functionapp identity show \
  --name <your-function-app-name> \
  --resource-group <your-resource-group> \
  --query principalId -o tsv)

echo "Function App Principal ID: $FUNCTION_PRINCIPAL_ID"
```

---

## 🔐 Azure RBAC Configuration

Grant the required Azure RBAC roles to your managed identities.

### 1. Azure OpenAI Permissions

```bash
# Get Azure OpenAI resource ID
OPENAI_RESOURCE_ID=$(az cognitiveservices account show \
  --name <your-openai-account-name> \
  --resource-group <your-resource-group> \
  --query id -o tsv)

# Grant App Service access to Azure OpenAI
az role assignment create \
  --role "Cognitive Services OpenAI User" \
  --assignee-object-id $WEBAPP_PRINCIPAL_ID \
  --scope $OPENAI_RESOURCE_ID

# Grant Function App access to Azure OpenAI
az role assignment create \
  --role "Cognitive Services OpenAI User" \
  --assignee-object-id $FUNCTION_PRINCIPAL_ID \
  --scope $OPENAI_RESOURCE_ID

echo "✅ Azure OpenAI permissions granted"
```

### 2. Azure AI Search Permissions

```bash
# Get Azure AI Search resource ID
SEARCH_RESOURCE_ID=$(az search service show \
  --name <your-search-service-name> \
  --resource-group <your-resource-group> \
  --query id -o tsv)

# Grant Function App READ access to AI Search
az role assignment create \
  --role "Search Index Data Reader" \
  --assignee-object-id $FUNCTION_PRINCIPAL_ID \
  --scope $SEARCH_RESOURCE_ID

# Grant App Service (for data pipeline) WRITE access to AI Search
az role assignment create \
  --role "Search Index Data Contributor" \
  --assignee-object-id $WEBAPP_PRINCIPAL_ID \
  --scope $SEARCH_RESOURCE_ID

echo "✅ Azure AI Search permissions granted"
```

### 3. Document Intelligence Permissions

```bash
# Get Document Intelligence resource ID
DOC_INTEL_RESOURCE_ID=$(az cognitiveservices account show \
  --name <your-doc-intel-account-name> \
  --resource-group <your-resource-group> \
  --query id -o tsv)

# Grant App Service access to Document Intelligence
az role assignment create \
  --role "Cognitive Services User" \
  --assignee-object-id $WEBAPP_PRINCIPAL_ID \
  --scope $DOC_INTEL_RESOURCE_ID

echo "✅ Document Intelligence permissions granted"
```

### 4. Blob Storage Permissions

```bash
# Get Storage Account resource ID
STORAGE_RESOURCE_ID=$(az storage account show \
  --name <your-storage-account-name> \
  --resource-group <your-resource-group> \
  --query id -o tsv)

# Grant App Service access to Blob Storage
az role assignment create \
  --role "Storage Blob Data Contributor" \
  --assignee-object-id $WEBAPP_PRINCIPAL_ID \
  --scope $STORAGE_RESOURCE_ID

echo "✅ Blob Storage permissions granted"
```

### 5. Verify Role Assignments

```bash
# Check App Service role assignments
echo "App Service ($WEBAPP_PRINCIPAL_ID) role assignments:"
az role assignment list --assignee $WEBAPP_PRINCIPAL_ID --output table

# Check Function App role assignments
echo "Function App ($FUNCTION_PRINCIPAL_ID) role assignments:"
az role assignment list --assignee $FUNCTION_PRINCIPAL_ID --output table
```

---

## 🔧 Environment Variable Changes

### REMOVE These Variables (No Longer Needed)

❌ Delete these from your `.env` file and App Service/Function App configuration:

```bash
# ❌ REMOVE - No longer needed with managed identity
AZURE_OPENAI_KEY
AZURE_AI_SEARCH_KEY
Azure_Document_Intelligence_Key
Azure_blob_connection
FOUNDRY_PROJECT_KEY  # If using managed identity for AI Foundry
```

### ADD These Variables (Required)

✅ Add these to your `.env` file and App Service/Function App configuration:

```bash
# Storage Account Name (replaces connection string)
STORAGE_ACCOUNT_NAME=<your-storage-account-name>

# Azure Key Vault URL (optional, for enhanced security)
AZURE_KEY_VAULT_URL=https://<your-keyvault-name>.vault.azure.net/

# OpenAI GPT Deployment Name (previously hardcoded)
AZURE_OPENAI_GPT_DEPLOYMENT=gpt-4o-2

# Function Connection ID (for secure OpenAPI tool)
AZURE_FUNCTION_CONNECTION_ID=<connection-id-from-ai-foundry>

# For local development only (DO NOT USE IN PRODUCTION)
USE_ANONYMOUS_AUTH=false
```

### KEEP These Variables (Still Required)

✅ Keep these variables (endpoints, not secrets):

```bash
# Azure service endpoints
AZURE_OPENAI_ENDPOINT=https://<your-openai>.openai.azure.com/
AZURE_AI_SEARCH_ENDPOINT=https://<your-search>.search.windows.net
AZURE_AI_SEARCH_INDEX_NAME=cw-architectures-index
Azure_Document_Intelligence_Endpoint=https://<your-region>.api.cognitive.microsoft.com/
AZURE_AI_PROJECT_ENDPOINT=https://<your-project>.services.ai.azure.com/api/projects/<project-name>
AZURE_AISEARCH_FUNCTION_TOOL_URI=https://<your-function>.azurewebsites.net

# Azure OpenAI deployment names
Azure_OpenAI_Embedding_Deployment_Name=text-embedding-3-large

# Blob container names
Azure_Blob_input_container_name=input-pdfs
Azure_Blob_output_container_name=output-figures

# Bot configuration
FOUNDRY_AGENT_ID=<your-agent-id>
FOUNDRY_PROJECT_ENDPOINT=<your-project-endpoint>
FOUNDRY_AGENT_APP_GROUP_NAME=<your-azure-ad-group-name>  # ✅ FIXED: was "DUMMY_APP_GROUP"
```

### Update App Service Configuration

```bash
# Remove API key variables
az webapp config appsettings delete \
  --name <your-webapp-name> \
  --resource-group <your-resource-group> \
  --setting-names AZURE_OPENAI_KEY AZURE_AI_SEARCH_KEY Azure_Document_Intelligence_Key Azure_blob_connection

# Add new required variables
az webapp config appsettings set \
  --name <your-webapp-name> \
  --resource-group <your-resource-group> \
  --settings \
    STORAGE_ACCOUNT_NAME="<your-storage-account-name>" \
    AZURE_OPENAI_GPT_DEPLOYMENT="gpt-4o-2" \
    AZURE_KEY_VAULT_URL="https://<your-keyvault>.vault.azure.net/"
```

### Update Function App Configuration

```bash
# Remove API key variables
az functionapp config appsettings delete \
  --name <your-function-app-name> \
  --resource-group <your-resource-group> \
  --setting-names AZURE_OPENAI_KEY AZURE_AI_SEARCH_KEY

# Add new required variables
az functionapp config appsettings set \
  --name <your-function-app-name> \
  --resource-group <your-resource-group> \
  --settings \
    USE_ANONYMOUS_AUTH="false"
```

---

## 🔄 Code Migration Steps

### Step 1: Update requirements.txt

Add the new dependencies:

```bash
# In the root directory
pip install azure-keyvault-secrets
```

The new `requirements.txt` additions:
```
azure-keyvault-secrets>=4.8.0
```

### Step 2: Replace Researcher Agent

```bash
# Backup the original file
cp scripts/agents/researcher_agent.py scripts/agents/researcher_agent_backup.py

# Replace with secure version
cp scripts/agents/researcher_agent_secure.py scripts/agents/researcher_agent.py
```

### Step 3: Replace Data Ingestion Pipeline

```bash
# Backup the original file
cp scripts/create_and_upload_index.py scripts/create_and_upload_index_backup.py

# Replace with secure version
cp scripts/create_and_upload_index_secure.py scripts/create_and_upload_index.py
```

### Step 4: Update bot.py Configuration Fix

Fix the environment variable bug in `src/config.py`:

```python
# OLD (line 25) - WRONG VARIABLE NAME
FOUNDRY_AGENT_APP_GROUP_NAME = os.environ.get("DUMMY_APP_GROUP", "")

# NEW (line 25) - CORRECT VARIABLE NAME
FOUNDRY_AGENT_APP_GROUP_NAME = os.environ.get("FOUNDRY_AGENT_APP_GROUP_NAME")

# Add validation
if not FOUNDRY_AGENT_APP_GROUP_NAME:
    raise ValueError("FOUNDRY_AGENT_APP_GROUP_NAME environment variable is required")
```

### Step 5: Update Azure Function (ai_search_logic.py)

Replace API key authentication with managed identity in `scripts/tools/az-func-open-api/ai_search_logic.py`:

```python
# OLD - Line 82
credential = AzureKeyCredential(key)

# NEW - Line 82
credential = DefaultAzureCredential()

# OLD - Line 48 (for embeddings)
_embeddings_model = AzureOpenAIEmbeddings(
    azure_endpoint=endpoint,
    api_key=key,  # ❌ API key
    azure_deployment=model_name
)

# NEW - Line 48 (for embeddings)
from azure.identity import get_bearer_token_provider

token_provider = get_bearer_token_provider(
    DefaultAzureCredential(),
    "https://cognitiveservices.azure.com/.default"
)

from openai import AzureOpenAI
_embeddings_client = AzureOpenAI(
    azure_endpoint=endpoint,
    azure_ad_token_provider=token_provider,  # ✅ Managed Identity
    api_version="2024-12-01-preview"
)

# Update embedding call to use openai client instead of langchain
```

### Step 6: Fix API Key Logging

In `scripts/tools/az-func-open-api/ai_search_logic.py` line 33:

```python
# OLD - Line 33 (SECURITY VULNERABILITY!)
logging.info(f"Key configured: {key}")

# NEW - Line 33 (SECURE)
logging.info(f"Key configured: {'Yes' if key else 'No'}")
```

---

## 🧪 Testing the Migration

### Test 1: Local Development

```bash
# Set environment variables
export AZURE_OPENAI_ENDPOINT="https://<your-openai>.openai.azure.com/"
export AZURE_AI_SEARCH_ENDPOINT="https://<your-search>.search.windows.net"
# ... (set other required endpoints)

# Test researcher agent
python scripts/agents/researcher_agent.py

# Expected output:
# ✅ DefaultAzureCredential initialized for managed identity authentication
# ✅ Azure AI Search client initialized
# ✅ Azure OpenAI embeddings client initialized
# ✅ Azure AI Project client initialized
```

### Test 2: Data Pipeline

```bash
# Test data ingestion pipeline
python scripts/create_and_upload_index.py

# Expected output:
# 🔐 Initializing Azure service clients with managed identity...
# ✅ DefaultAzureCredential initialized
# ✅ Document Intelligence client initialized
# ✅ Azure OpenAI client initialized
# ✅ Azure AI Search clients initialized
# ✅ Blob Storage client initialized
```

### Test 3: Verify Managed Identity

```bash
# From Azure Cloud Shell or authenticated environment
az login --identity

# If successful, managed identity is working
```

### Test 4: End-to-End Test

1. Upload a test PDF to the input blob container
2. Run the data ingestion pipeline
3. Verify documents are indexed in Azure AI Search
4. Query the researcher agent
5. Verify responses are returned correctly

---

## 🐛 Troubleshooting

### Error: "DefaultAzureCredential failed to retrieve a token"

**Cause**: Managed identity not enabled or RBAC not configured.

**Solution**:
```bash
# 1. Verify managed identity is enabled
az webapp identity show --name <webapp-name> --resource-group <rg>

# 2. Verify RBAC assignments
az role assignment list --assignee <principal-id> --output table

# 3. Wait 5-10 minutes for RBAC propagation
```

### Error: "Configuration validation failed"

**Cause**: Missing or invalid environment variables.

**Solution**:
```bash
# Check all required variables are set
az webapp config appsettings list \
  --name <webapp-name> \
  --resource-group <rg> \
  --output table

# Verify endpoints are HTTPS and not test/demo URLs
```

### Error: "AuthorizationPermissionMismatch" from Azure Services

**Cause**: Insufficient RBAC permissions.

**Solution**:
```bash
# Check the specific role required by the service
# Azure OpenAI: "Cognitive Services OpenAI User"
# AI Search: "Search Index Data Reader" or "Search Index Data Contributor"
# Blob Storage: "Storage Blob Data Contributor"

# Grant the missing role
az role assignment create \
  --role "<role-name>" \
  --assignee-object-id <principal-id> \
  --scope <resource-id>
```

### Error: "Key Vault secret not found"

**Cause**: Azure Key Vault not configured or secrets not added.

**Solution**:
```bash
# Option 1: Use environment variables instead (for now)
# Don't set AZURE_KEY_VAULT_URL

# Option 2: Configure Key Vault properly
az keyvault create --name <kv-name> --resource-group <rg>
az keyvault secret set --vault-name <kv-name> --name "secret-name" --value "secret-value"

# Grant Key Vault access
az role assignment create \
  --role "Key Vault Secrets User" \
  --assignee-object-id <principal-id> \
  --scope /subscriptions/<sub-id>/resourceGroups/<rg>/providers/Microsoft.KeyVault/vaults/<kv-name>
```

### Local Development: "Managed Identity unavailable"

**Cause**: DefaultAzureCredential requires Azure authentication locally.

**Solution**:
```bash
# Option 1: Use Azure CLI login
az login
az account set --subscription <subscription-id>

# Option 2: Use Service Principal
export AZURE_CLIENT_ID="<client-id>"
export AZURE_CLIENT_SECRET="<client-secret>"
export AZURE_TENANT_ID="<tenant-id>"

# Option 3: Keep API keys in .env ONLY for local dev
# (DO NOT commit .env to source control)
```

---

## ✅ Migration Checklist

Use this checklist to track your migration progress:

### Infrastructure Setup
- [ ] Enable managed identity on App Service
- [ ] Enable managed identity on Function App
- [ ] Grant Azure OpenAI RBAC roles
- [ ] Grant Azure AI Search RBAC roles
- [ ] Grant Document Intelligence RBAC roles
- [ ] Grant Blob Storage RBAC roles
- [ ] (Optional) Create Azure Key Vault
- [ ] (Optional) Migrate secrets to Key Vault

### Configuration Updates
- [ ] Remove API key environment variables
- [ ] Add new required environment variables
- [ ] Fix FOUNDRY_AGENT_APP_GROUP_NAME variable name
- [ ] Update App Service configuration
- [ ] Update Function App configuration
- [ ] Update local .env file (no API keys!)

### Code Updates
- [ ] Install new dependencies (azure-keyvault-secrets)
- [ ] Replace researcher_agent.py with secure version
- [ ] Replace create_and_upload_index.py with secure version
- [ ] Update bot.py config.py fix
- [ ] Update Azure Function ai_search_logic.py
- [ ] Fix API key logging vulnerability
- [ ] Remove hardcoded test endpoints

### Testing
- [ ] Test local development with Azure CLI login
- [ ] Test data ingestion pipeline
- [ ] Test researcher agent queries
- [ ] Test Azure Function endpoints
- [ ] Test end-to-end bot conversation
- [ ] Verify no secrets in logs

### Deployment
- [ ] Deploy updated code to App Service
- [ ] Deploy updated code to Function App
- [ ] Restart App Service
- [ ] Restart Function App
- [ ] Monitor for errors in Application Insights
- [ ] Verify production functionality

### Cleanup
- [ ] Rotate old API keys (invalidate them)
- [ ] Remove backup files with API keys
- [ ] Update documentation
- [ ] Train team on new security practices

---

## 📚 Additional Resources

- [Azure Managed Identities Overview](https://learn.microsoft.com/en-us/azure/active-directory/managed-identities-azure-resources/overview)
- [Azure RBAC Documentation](https://learn.microsoft.com/en-us/azure/role-based-access-control/overview)
- [DefaultAzureCredential Documentation](https://learn.microsoft.com/en-us/python/api/azure-identity/azure.identity.defaultazurecredential)
- [Azure OpenAI with Managed Identity](https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/managed-identity)
- [Azure AI Search RBAC](https://learn.microsoft.com/en-us/azure/search/search-security-rbac)

---

## 🆘 Support

If you encounter issues during migration:

1. Check the [Troubleshooting](#troubleshooting) section
2. Review Azure service logs in Application Insights
3. Verify RBAC permissions with `az role assignment list`
4. Check environment variables are correctly set
5. Ensure managed identity is enabled and has propagated (wait 5-10 minutes)

For urgent issues, check:
- Azure Portal > your-service > Identity > Status should be "On"
- Azure Portal > your-service > Configuration > check environment variables
- Azure Portal > IAM > Role assignments > verify your managed identity has required roles
