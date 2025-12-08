"""
Unit tests for scripts/utils/secrets_manager.py

Tests the secure secrets management functionality including:
- Azure Key Vault integration
- Fallback to environment variables
- Caching behavior
- Error handling
"""

import os
import pytest
from unittest.mock import Mock, patch, MagicMock
from azure.core.exceptions import ResourceNotFoundError, AzureError

# Add scripts directory to path
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts" / "utils"))

from secrets_manager import SecretsManager, get_secrets_manager, get_secret


class TestSecretsManagerInitialization:
    """Test SecretsManager initialization."""

    def test_init_with_key_vault_url(self):
        """Test initialization with Key Vault URL."""
        with patch.dict(os.environ, {"AZURE_KEY_VAULT_URL": "https://test-kv.vault.azure.net/"}):
            with patch("secrets_manager.SecretClient") as mock_client:
                with patch("secrets_manager.DefaultAzureCredential"):
                    manager = SecretsManager()

                    assert manager.key_vault_url == "https://test-kv.vault.azure.net/"
                    assert manager.use_key_vault is True
                    mock_client.assert_called_once()

    def test_init_without_key_vault_url(self):
        """Test initialization without Key Vault URL (fallback mode)."""
        with patch.dict(os.environ, {}, clear=True):
            manager = SecretsManager()

            assert manager.key_vault_url is None
            assert manager.use_key_vault is False
            assert manager.client is None

    def test_init_with_key_vault_error(self):
        """Test initialization when Key Vault connection fails."""
        with patch.dict(os.environ, {"AZURE_KEY_VAULT_URL": "https://test-kv.vault.azure.net/"}):
            with patch("secrets_manager.SecretClient", side_effect=Exception("Connection failed")):
                with patch("secrets_manager.DefaultAzureCredential"):
                    manager = SecretsManager()

                    # Should fall back to env vars
                    assert manager.use_key_vault is False


class TestSecretsManagerGetSecret:
    """Test SecretsManager.get_secret() method."""

    def test_get_secret_from_key_vault(self):
        """Test retrieving secret from Key Vault."""
        mock_secret = Mock()
        mock_secret.value = "secret-value-from-kv"

        with patch.dict(os.environ, {"AZURE_KEY_VAULT_URL": "https://test-kv.vault.azure.net/"}):
            manager = SecretsManager()
            manager.use_key_vault = True
            manager.client = Mock()
            manager.client.get_secret.return_value = mock_secret

            # Clear cache
            manager.get_secret.cache_clear()

            result = manager.get_secret("test-secret")

            assert result == "secret-value-from-kv"
            manager.client.get_secret.assert_called_once_with("test-secret")

    def test_get_secret_from_env_var(self):
        """Test retrieving secret from environment variable."""
        with patch.dict(os.environ, {"TEST_SECRET": "env-secret-value"}):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            result = manager.get_secret("test-secret")

            assert result == "env-secret-value"

    def test_get_secret_fallback_from_kv_to_env(self):
        """Test fallback from Key Vault to environment variable."""
        with patch.dict(os.environ, {"TEST_SECRET": "env-fallback-value"}):
            manager = SecretsManager()
            manager.use_key_vault = True
            manager.client = Mock()
            manager.client.get_secret.side_effect = ResourceNotFoundError("Not found in KV")

            # Clear cache
            manager.get_secret.cache_clear()

            result = manager.get_secret("test-secret")

            assert result == "env-fallback-value"

    def test_get_secret_required_not_found(self):
        """Test error when required secret not found."""
        with patch.dict(os.environ, {}, clear=True):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            with pytest.raises(ValueError, match="Required secret 'missing-secret' not found"):
                manager.get_secret("missing-secret", required=True)

    def test_get_secret_optional_not_found(self):
        """Test optional secret returns None when not found."""
        with patch.dict(os.environ, {}, clear=True):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            result = manager.get_secret("optional-secret", required=False)

            assert result is None

    def test_get_secret_caching(self):
        """Test that secrets are cached after first retrieval."""
        mock_secret = Mock()
        mock_secret.value = "cached-value"

        with patch.dict(os.environ, {"AZURE_KEY_VAULT_URL": "https://test-kv.vault.azure.net/"}):
            manager = SecretsManager()
            manager.use_key_vault = True
            manager.client = Mock()
            manager.client.get_secret.return_value = mock_secret

            # Clear cache
            manager.get_secret.cache_clear()

            # First call
            result1 = manager.get_secret("cached-secret")
            # Second call (should use cache)
            result2 = manager.get_secret("cached-secret")

            assert result1 == "cached-value"
            assert result2 == "cached-value"
            # Should only call Key Vault once due to caching
            manager.client.get_secret.assert_called_once()

    def test_get_secret_azure_error_handling(self):
        """Test handling of Azure errors."""
        with patch.dict(os.environ, {}):
            manager = SecretsManager()
            manager.use_key_vault = True
            manager.client = Mock()
            manager.client.get_secret.side_effect = AzureError("Azure service error")

            # Clear cache
            manager.get_secret.cache_clear()

            # Should fall back to env var
            with pytest.raises(ValueError, match="Required secret 'error-secret' not found"):
                manager.get_secret("error-secret", required=True)


class TestSecretsManagerBatch:
    """Test SecretsManager.get_secrets_batch() method."""

    def test_get_secrets_batch_all_required(self):
        """Test batch retrieval of all required secrets."""
        with patch.dict(os.environ, {
            "SECRET_ONE": "value1",
            "SECRET_TWO": "value2",
            "SECRET_THREE": "value3"
        }):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            secrets = {
                "secret-one": True,
                "secret-two": True,
                "secret-three": True
            }

            result = manager.get_secrets_batch(secrets)

            assert result["secret-one"] == "value1"
            assert result["secret-two"] == "value2"
            assert result["secret-three"] == "value3"

    def test_get_secrets_batch_mixed_required_optional(self):
        """Test batch retrieval with mix of required and optional secrets."""
        with patch.dict(os.environ, {
            "REQUIRED_SECRET": "required-value"
        }):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            secrets = {
                "required-secret": True,
                "optional-secret": False
            }

            result = manager.get_secrets_batch(secrets)

            assert result["required-secret"] == "required-value"
            assert result["optional-secret"] is None

    def test_get_secrets_batch_missing_required(self):
        """Test error when required secret missing in batch."""
        with patch.dict(os.environ, {}):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            secrets = {
                "missing-required": True
            }

            with pytest.raises(ValueError, match="Failed to retrieve required secrets"):
                manager.get_secrets_batch(secrets)


class TestSecretsManagerValidation:
    """Test SecretsManager.validate_configuration() method."""

    def test_validate_configuration_with_key_vault(self):
        """Test validation with Key Vault configured."""
        with patch.dict(os.environ, {"AZURE_KEY_VAULT_URL": "https://test-kv.vault.azure.net/"}):
            manager = SecretsManager()
            manager.use_key_vault = True

            result = manager.validate_configuration()

            assert result is True

    def test_validate_configuration_with_env_vars(self):
        """Test validation with environment variables."""
        with patch.dict(os.environ, {"SOME_VAR": "value"}):
            manager = SecretsManager()
            manager.use_key_vault = False

            result = manager.validate_configuration()

            assert result is True

    def test_validate_configuration_no_source(self):
        """Test validation fails when no secret source available."""
        with patch.dict(os.environ, {}, clear=True):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Mock os.environ.keys() to return empty
            with patch("os.environ.keys", return_value=[]):
                result = manager.validate_configuration()

                assert result is False


class TestGlobalFunctions:
    """Test global convenience functions."""

    def test_get_secrets_manager_singleton(self):
        """Test that get_secrets_manager returns singleton."""
        # Clear global instance
        import secrets_manager
        secrets_manager._secrets_manager_instance = None

        manager1 = get_secrets_manager()
        manager2 = get_secrets_manager()

        assert manager1 is manager2

    def test_get_secret_convenience_function(self):
        """Test get_secret convenience function."""
        with patch.dict(os.environ, {"TEST_SECRET": "convenience-value"}):
            # Clear global instance and cache
            import secrets_manager
            secrets_manager._secrets_manager_instance = None

            result = get_secret("test-secret")

            assert result == "convenience-value"


@pytest.mark.security
class TestSecurityFeatures:
    """Test security-specific features."""

    def test_no_secrets_in_logs(self, caplog):
        """Test that secret values are never logged."""
        with patch.dict(os.environ, {"SUPER_SECRET": "do-not-log-this"}):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            with caplog.at_level("DEBUG"):
                result = manager.get_secret("super-secret")

            # Check that the secret value is NOT in any log messages
            for record in caplog.records:
                assert "do-not-log-this" not in record.message

            assert result == "do-not-log-this"

    def test_secret_name_conversion(self):
        """Test that secret names are properly converted to env var format."""
        with patch.dict(os.environ, {"AZURE_OPENAI_KEY": "converted-value"}):
            manager = SecretsManager()
            manager.use_key_vault = False

            # Clear cache
            manager.get_secret.cache_clear()

            # Test with hyphens (should convert to underscores)
            result = manager.get_secret("azure-openai-key")

            assert result == "converted-value"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
