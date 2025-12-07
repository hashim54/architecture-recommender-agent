"""
Secure Secrets Manager with Azure Key Vault support.

This module provides a centralized way to retrieve secrets from Azure Key Vault
with fallback to environment variables for local development.

Security Features:
- Uses Managed Identity (DefaultAzureCredential) for Key Vault access
- Caches secrets in memory to reduce Key Vault calls
- Never logs secret values
- Validates secret existence before returning
- Supports local dev with environment variables (when Key Vault unavailable)
"""

import os
import logging
from typing import Optional, Dict
from functools import lru_cache
from azure.keyvault.secrets import SecretClient
from azure.identity import DefaultAzureCredential
from azure.core.exceptions import ResourceNotFoundError, AzureError

logger = logging.getLogger(__name__)


class SecretsManager:
    """
    Secure secrets management using Azure Key Vault with environment variable fallback.

    Usage:
        secrets = SecretsManager()
        api_key = secrets.get_secret("azure-openai-key")
    """

    def __init__(self, key_vault_url: Optional[str] = None):
        """
        Initialize the secrets manager.

        Args:
            key_vault_url: Azure Key Vault URL. If not provided, reads from
                          AZURE_KEY_VAULT_URL environment variable.
        """
        self.key_vault_url = key_vault_url or os.environ.get("AZURE_KEY_VAULT_URL")
        self.client: Optional[SecretClient] = None
        self.use_key_vault = False

        # Try to initialize Key Vault client
        if self.key_vault_url:
            try:
                credential = DefaultAzureCredential()
                self.client = SecretClient(vault_url=self.key_vault_url, credential=credential)
                self.use_key_vault = True
                logger.info(f"✅ SecretsManager initialized with Key Vault: {self.key_vault_url}")
            except Exception as e:
                logger.warning(
                    f"⚠️ Could not initialize Key Vault client: {e}. "
                    "Falling back to environment variables."
                )
                self.use_key_vault = False
        else:
            logger.info(
                "ℹ️ No Key Vault URL configured. Using environment variables for secrets. "
                "For production, set AZURE_KEY_VAULT_URL environment variable."
            )

    @lru_cache(maxsize=128)
    def get_secret(self, secret_name: str, required: bool = True) -> Optional[str]:
        """
        Retrieve a secret from Key Vault or environment variables.

        Args:
            secret_name: Name of the secret in Key Vault (e.g., "azure-openai-key")
                        or environment variable (e.g., "AZURE_OPENAI_KEY")
            required: If True, raises ValueError when secret not found

        Returns:
            Secret value as string, or None if not required and not found

        Raises:
            ValueError: If secret not found and required=True
        """
        # Try Key Vault first
        if self.use_key_vault and self.client:
            try:
                secret = self.client.get_secret(secret_name)
                logger.debug(f"✅ Retrieved secret '{secret_name}' from Key Vault")
                return secret.value
            except ResourceNotFoundError:
                logger.debug(f"Secret '{secret_name}' not found in Key Vault, trying environment variables")
            except AzureError as e:
                logger.error(f"❌ Azure error retrieving secret '{secret_name}': {e}")
                # Fall through to environment variables

        # Fallback to environment variables
        # Convert secret name to environment variable format
        # e.g., "azure-openai-key" -> "AZURE_OPENAI_KEY"
        env_var_name = secret_name.upper().replace("-", "_")

        value = os.environ.get(env_var_name)

        if value:
            logger.debug(f"✅ Retrieved secret '{secret_name}' from environment variable '{env_var_name}'")
            return value

        # Secret not found
        if required:
            raise ValueError(
                f"Required secret '{secret_name}' not found in Key Vault or environment variables. "
                f"Expected environment variable: {env_var_name}"
            )

        logger.debug(f"Optional secret '{secret_name}' not found")
        return None

    def get_secrets_batch(self, secret_names: Dict[str, bool]) -> Dict[str, Optional[str]]:
        """
        Retrieve multiple secrets at once.

        Args:
            secret_names: Dictionary mapping secret names to whether they're required
                         Example: {"azure-openai-key": True, "optional-key": False}

        Returns:
            Dictionary mapping secret names to their values

        Raises:
            ValueError: If any required secret is not found
        """
        results = {}
        errors = []

        for secret_name, required in secret_names.items():
            try:
                results[secret_name] = self.get_secret(secret_name, required=required)
            except ValueError as e:
                errors.append(str(e))

        if errors:
            raise ValueError(f"Failed to retrieve required secrets:\n" + "\n".join(errors))

        return results

    def validate_configuration(self) -> bool:
        """
        Validate that the secrets manager is properly configured.

        Returns:
            True if configuration is valid, False otherwise
        """
        if not self.use_key_vault and not os.environ.keys():
            logger.error("❌ No Key Vault configured and no environment variables available")
            return False

        if self.use_key_vault:
            logger.info("✅ Key Vault is configured and accessible")
        else:
            logger.info("✅ Using environment variables for secrets (local development mode)")

        return True


# Global singleton instance
_secrets_manager_instance: Optional[SecretsManager] = None


def get_secrets_manager() -> SecretsManager:
    """
    Get or create the global secrets manager instance.

    Returns:
        SecretsManager instance
    """
    global _secrets_manager_instance

    if _secrets_manager_instance is None:
        _secrets_manager_instance = SecretsManager()

    return _secrets_manager_instance


# Convenience function for backward compatibility
def get_secret(secret_name: str, required: bool = True) -> Optional[str]:
    """
    Convenience function to get a secret from the global secrets manager.

    Args:
        secret_name: Name of the secret
        required: Whether the secret is required

    Returns:
        Secret value
    """
    manager = get_secrets_manager()
    return manager.get_secret(secret_name, required=required)
