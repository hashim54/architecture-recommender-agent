"""
Unit tests for scripts/utils/config_validator.py

Tests the configuration validation functionality including:
- Endpoint URL validation
- HTTPS enforcement
- Test endpoint detection
- Configuration validation
"""

import os
import pytest
from unittest.mock import patch

# Add scripts directory to path
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts" / "utils"))

from config_validator import (
    ConfigValidator,
    ValidationResult,
    RESEARCHER_AGENT_CONFIG,
    DATA_PIPELINE_CONFIG
)


class TestEndpointValidation:
    """Test ConfigValidator.validate_endpoint_url() method."""

    def test_valid_https_azure_endpoint(self):
        """Test validation of valid HTTPS Azure endpoint."""
        endpoint = "https://myservice.openai.azure.com/"
        service_name = "Azure OpenAI"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is True
        assert len(errors) == 0

    def test_http_endpoint_rejected(self):
        """Test that HTTP endpoints are rejected."""
        endpoint = "http://insecure.azure.com/"
        service_name = "Test Service"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is False
        assert any("must use HTTPS" in error for error in errors)

    def test_empty_endpoint(self):
        """Test validation of empty endpoint."""
        endpoint = ""
        service_name = "Test Service"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is False
        assert any("empty or not configured" in error for error in errors)

    def test_none_endpoint(self):
        """Test validation of None endpoint."""
        endpoint = None
        service_name = "Test Service"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is False
        assert any("empty or not configured" in error for error in errors)

    @pytest.mark.security
    def test_test_endpoint_detected(self):
        """Test detection of test/demo endpoints."""
        test_endpoints = [
            "https://vectordbdemo.search.windows.net",
            "https://demojul25.services.ai.azure.com",
            "https://localhost:8000",
            "https://example.com",
            "https://contoso.com"
        ]

        for endpoint in test_endpoints:
            is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, "Test Service")

            assert is_valid is False
            assert any("test/demo endpoint" in error for error in errors), f"Failed to detect test endpoint: {endpoint}"

    def test_non_azure_domain_rejected(self):
        """Test that non-Azure domains are rejected."""
        endpoint = "https://malicious.com/api"
        service_name = "Test Service"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is False
        assert any("not appear to be a valid Azure domain" in error for error in errors)

    def test_various_azure_domains_accepted(self):
        """Test that various Azure domains are accepted."""
        valid_endpoints = [
            "https://myservice.azure.com",
            "https://myservice.azure.net",
            "https://myservice.windows.net",
            "https://myservice.azurewebsites.net",
            "https://myservice.microsoftonline.com"
        ]

        for endpoint in valid_endpoints:
            is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, "Test Service")

            assert is_valid is True, f"Should accept valid Azure endpoint: {endpoint}"
            assert len(errors) == 0

    def test_invalid_url_format(self):
        """Test handling of invalid URL format."""
        endpoint = "not-a-valid-url"
        service_name = "Test Service"

        is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, service_name)

        assert is_valid is False
        # Should either detect non-Azure domain or invalid format


class TestAzureConfigValidation:
    """Test ConfigValidator.validate_azure_config() method."""

    def test_valid_required_config(self):
        """Test validation with all required config present."""
        config_requirements = {
            "AZURE_OPENAI_ENDPOINT": {
                "required": True,
                "type": "endpoint",
                "service_name": "Azure OpenAI"
            },
            "AZURE_OPENAI_DEPLOYMENT": {
                "required": True,
                "type": "string",
                "min_length": 1
            }
        }

        with patch.dict(os.environ, {
            "AZURE_OPENAI_ENDPOINT": "https://myopenai.openai.azure.com/",
            "AZURE_OPENAI_DEPLOYMENT": "gpt-4"
        }):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is True
            assert len(result.errors) == 0

    def test_missing_required_config(self):
        """Test validation with missing required config."""
        config_requirements = {
            "REQUIRED_SETTING": {
                "required": True,
                "type": "string"
            }
        }

        with patch.dict(os.environ, {}, clear=True):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is False
            assert len(result.errors) > 0
            assert any("REQUIRED_SETTING" in error and "not set" in error for error in result.errors)

    def test_optional_config_missing(self):
        """Test validation with missing optional config."""
        config_requirements = {
            "OPTIONAL_SETTING": {
                "required": False,
                "type": "string"
            }
        }

        with patch.dict(os.environ, {}, clear=True):
            result = ConfigValidator.validate_azure_config(config_requirements)

            # Should be valid even if optional is missing
            assert result.is_valid is True
            assert len(result.errors) == 0

    def test_string_length_validation(self):
        """Test string length validation."""
        config_requirements = {
            "SHORT_STRING": {
                "required": True,
                "type": "string",
                "min_length": 5,
                "max_length": 10
            }
        }

        # Test too short
        with patch.dict(os.environ, {"SHORT_STRING": "abc"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is False
            assert any("too short" in error for error in result.errors)

        # Test too long
        with patch.dict(os.environ, {"SHORT_STRING": "this-is-way-too-long"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is False
            assert any("too long" in error for error in result.errors)

        # Test valid length
        with patch.dict(os.environ, {"SHORT_STRING": "valid"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is True

    def test_integer_validation(self):
        """Test integer type validation."""
        config_requirements = {
            "PORT": {
                "required": True,
                "type": "integer",
                "min_value": 1000,
                "max_value": 9999
            }
        }

        # Test valid integer
        with patch.dict(os.environ, {"PORT": "8080"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is True

        # Test non-integer
        with patch.dict(os.environ, {"PORT": "not-a-number"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is False
            assert any("must be an integer" in error for error in result.errors)

        # Test out of range
        with patch.dict(os.environ, {"PORT": "999"}):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is False
            assert any("must be between" in error for error in result.errors)

    @pytest.mark.security
    def test_deprecated_api_key_warning(self):
        """Test warning for deprecated API key usage."""
        config_requirements = {
            "AZURE_OPENAI_ENDPOINT": {
                "required": True,
                "type": "endpoint",
                "service_name": "Azure OpenAI"
            }
        }

        with patch.dict(os.environ, {
            "AZURE_OPENAI_ENDPOINT": "https://myopenai.openai.azure.com/",
            "AZURE_OPENAI_KEY": "deprecated-api-key"  # Should generate warning
        }):
            result = ConfigValidator.validate_azure_config(config_requirements)

            assert result.is_valid is True  # Still valid, just warns
            assert len(result.warnings) > 0
            assert any("AZURE_OPENAI_KEY" in warning for warning in result.warnings)
            assert any("managed identity" in warning.lower() for warning in result.warnings)


class TestValidateAndLog:
    """Test ConfigValidator.validate_and_log() method."""

    def test_validate_and_log_success(self, caplog):
        """Test successful validation with logging."""
        import logging

        config_requirements = {
            "TEST_ENDPOINT": {
                "required": True,
                "type": "endpoint",
                "service_name": "Test Service"
            }
        }

        with patch.dict(os.environ, {"TEST_ENDPOINT": "https://test.azure.com/"}):
            with caplog.at_level(logging.INFO):
                result = ConfigValidator.validate_and_log(config_requirements)

                assert result is True
                assert any("validation passed" in record.message.lower() for record in caplog.records)

    def test_validate_and_log_failure(self):
        """Test failed validation raises ValueError."""
        config_requirements = {
            "MISSING_REQUIRED": {
                "required": True,
                "type": "string"
            }
        }

        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(ValueError, match="Configuration validation failed"):
                ConfigValidator.validate_and_log(config_requirements)

    def test_validate_and_log_warnings(self, caplog):
        """Test warnings are logged."""
        import logging

        config_requirements = {
            "SOME_ENDPOINT": {
                "required": True,
                "type": "endpoint",
                "service_name": "Test"
            }
        }

        with patch.dict(os.environ, {
            "SOME_ENDPOINT": "https://test.azure.com/",
            "AZURE_AI_SEARCH_KEY": "deprecated"
        }):
            with caplog.at_level(logging.WARNING):
                ConfigValidator.validate_and_log(config_requirements)

                assert any("deprecated" in record.message.lower() for record in caplog.records)


class TestPredefinedConfigs:
    """Test predefined configuration schemas."""

    def test_researcher_agent_config_structure(self):
        """Test RESEARCHER_AGENT_CONFIG is properly defined."""
        assert "AZURE_AI_SEARCH_ENDPOINT" in RESEARCHER_AGENT_CONFIG
        assert "AZURE_OPENAI_ENDPOINT" in RESEARCHER_AGENT_CONFIG
        assert "AZURE_AI_PROJECT_ENDPOINT" in RESEARCHER_AGENT_CONFIG

        # Check required fields
        for key, config in RESEARCHER_AGENT_CONFIG.items():
            assert "required" in config
            assert "type" in config

    def test_data_pipeline_config_structure(self):
        """Test DATA_PIPELINE_CONFIG is properly defined."""
        assert "Azure_Document_Intelligence_Endpoint" in DATA_PIPELINE_CONFIG
        assert "AZURE_OPENAI_ENDPOINT" in DATA_PIPELINE_CONFIG
        assert "AZURE_AI_SEARCH_ENDPOINT" in DATA_PIPELINE_CONFIG
        assert "STORAGE_ACCOUNT_NAME" in DATA_PIPELINE_CONFIG

        # Check required fields
        for key, config in DATA_PIPELINE_CONFIG.items():
            assert "required" in config
            assert "type" in config

    def test_researcher_agent_config_validation(self):
        """Test validation with RESEARCHER_AGENT_CONFIG."""
        with patch.dict(os.environ, {
            "AZURE_AI_SEARCH_ENDPOINT": "https://search.search.windows.net",
            "AZURE_AI_SEARCH_INDEX_NAME": "test-index",
            "AZURE_OPENAI_ENDPOINT": "https://openai.openai.azure.com/",
            "Azure_OpenAI_Embedding_Deployment_Name": "text-embedding-3-large",
            "AZURE_AI_PROJECT_ENDPOINT": "https://project.services.ai.azure.com/",
            "AZURE_AISEARCH_FUNCTION_TOOL_URI": "https://function.azurewebsites.net"
        }):
            result = ConfigValidator.validate_azure_config(RESEARCHER_AGENT_CONFIG)

            assert result.is_valid is True

    def test_data_pipeline_config_validation(self):
        """Test validation with DATA_PIPELINE_CONFIG."""
        with patch.dict(os.environ, {
            "Azure_Document_Intelligence_Endpoint": "https://docintel.cognitiveservices.azure.com/",
            "AZURE_OPENAI_ENDPOINT": "https://openai.openai.azure.com/",
            "AZURE_AI_SEARCH_ENDPOINT": "https://search.search.windows.net",
            "AZURE_AI_SEARCH_INDEX_NAME": "test-index",
            "Azure_OpenAI_Embedding_Deployment_Name": "text-embedding-3-large",
            "STORAGE_ACCOUNT_NAME": "mystorageaccount",
            "Azure_Blob_output_container_name": "output",
            "Azure_Blob_input_container_name": "input"
        }):
            result = ConfigValidator.validate_azure_config(DATA_PIPELINE_CONFIG)

            assert result.is_valid is True


@pytest.mark.security
class TestSecurityValidations:
    """Test security-specific validations."""

    def test_prevents_localhost_endpoints(self):
        """Test that localhost endpoints are rejected."""
        localhost_endpoints = [
            "https://localhost:8000",
            "https://127.0.0.1:8000",
            "http://localhost"
        ]

        for endpoint in localhost_endpoints:
            is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, "Service")

            assert is_valid is False

    def test_prevents_example_domains(self):
        """Test that example/demo domains are rejected."""
        example_domains = [
            "https://example.com",
            "https://contoso.com",
            "https://example.azure.com"
        ]

        for endpoint in example_domains:
            is_valid, errors = ConfigValidator.validate_endpoint_url(endpoint, "Service")

            assert is_valid is False

    def test_requires_https_not_http(self):
        """Test that HTTPS is required."""
        http_endpoint = "http://myservice.azure.com/"

        is_valid, errors = ConfigValidator.validate_endpoint_url(http_endpoint, "Service")

        assert is_valid is False
        assert any("HTTPS" in error for error in errors)


class TestValidationResult:
    """Test ValidationResult dataclass."""

    def test_validation_result_structure(self):
        """Test ValidationResult has correct structure."""
        result = ValidationResult(
            is_valid=True,
            errors=[],
            warnings=["test warning"]
        )

        assert result.is_valid is True
        assert len(result.errors) == 0
        assert len(result.warnings) == 1
        assert result.warnings[0] == "test warning"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
