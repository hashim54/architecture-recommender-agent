"""
Configuration Validator for Azure Service Connections.

This module validates that all required configuration is present and correctly formatted
before initializing Azure clients. Prevents runtime errors from missing/invalid config.

Security Features:
- Validates configuration without exposing secrets
- Fails fast on missing required configuration
- Validates endpoint URLs are HTTPS
- Checks for hardcoded test/demo endpoints
"""

import os
import logging
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class ValidationResult:
    """Result of a configuration validation check."""
    is_valid: bool
    errors: List[str]
    warnings: List[str]


class ConfigValidator:
    """Validates Azure service configuration for security and correctness."""

    # Known test/demo endpoints that should not be in production
    FORBIDDEN_ENDPOINTS = [
        "vectordbdemo.search.windows.net",
        "demojul25.services.ai.azure.com",
        "localhost",
        "127.0.0.1",
        "example.com",
        "contoso.com",
    ]

    @staticmethod
    def validate_endpoint_url(endpoint: str, service_name: str) -> Tuple[bool, List[str]]:
        """
        Validate an Azure service endpoint URL.

        Args:
            endpoint: The endpoint URL to validate
            service_name: Human-readable service name for error messages

        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors = []

        if not endpoint:
            errors.append(f"{service_name} endpoint is empty or not configured")
            return False, errors

        # Parse URL
        try:
            parsed = urlparse(endpoint)
        except Exception as e:
            errors.append(f"{service_name} endpoint is not a valid URL: {e}")
            return False, errors

        # Must use HTTPS
        if parsed.scheme != "https":
            errors.append(
                f"{service_name} endpoint must use HTTPS, got: {parsed.scheme}. "
                f"Endpoint: {endpoint}"
            )

        # Check for forbidden test endpoints
        hostname = parsed.hostname or ""
        for forbidden in ConfigValidator.FORBIDDEN_ENDPOINTS:
            if forbidden in hostname.lower():
                errors.append(
                    f"{service_name} endpoint appears to be a test/demo endpoint: {hostname}. "
                    "Please use your production Azure endpoint."
                )

        # Validate Azure service domains
        if not any(
            domain in hostname.lower()
            for domain in [
                ".azure.com",
                ".azure.net",
                ".windows.net",
                ".azurewebsites.net",
                ".microsoftonline.com",
            ]
        ):
            errors.append(
                f"{service_name} endpoint does not appear to be a valid Azure domain: {hostname}"
            )

        return len(errors) == 0, errors

    @staticmethod
    def validate_azure_config(config_requirements: Dict[str, Dict]) -> ValidationResult:
        """
        Validate Azure service configuration.

        Args:
            config_requirements: Dictionary mapping config names to their requirements
                Example: {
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

        Returns:
            ValidationResult with validation status and messages
        """
        errors = []
        warnings = []

        for config_name, requirements in config_requirements.items():
            value = os.environ.get(config_name)
            required = requirements.get("required", True)
            config_type = requirements.get("type", "string")

            # Check if required value is missing
            if required and not value:
                errors.append(
                    f"Required configuration '{config_name}' is not set. "
                    f"Please set this environment variable."
                )
                continue

            # Skip validation for optional missing values
            if not value:
                continue

            # Validate based on type
            if config_type == "endpoint":
                service_name = requirements.get("service_name", config_name)
                is_valid, endpoint_errors = ConfigValidator.validate_endpoint_url(
                    value, service_name
                )
                errors.extend(endpoint_errors)

            elif config_type == "string":
                min_length = requirements.get("min_length", 0)
                max_length = requirements.get("max_length", float("inf"))

                if len(value) < min_length:
                    errors.append(
                        f"Configuration '{config_name}' is too short "
                        f"(minimum {min_length} characters)"
                    )
                if len(value) > max_length:
                    errors.append(
                        f"Configuration '{config_name}' is too long "
                        f"(maximum {max_length} characters)"
                    )

            elif config_type == "integer":
                try:
                    int_value = int(value)
                    min_value = requirements.get("min_value", float("-inf"))
                    max_value = requirements.get("max_value", float("inf"))

                    if int_value < min_value or int_value > max_value:
                        errors.append(
                            f"Configuration '{config_name}' must be between "
                            f"{min_value} and {max_value}, got: {int_value}"
                        )
                except ValueError:
                    errors.append(f"Configuration '{config_name}' must be an integer, got: {value}")

        # Check for deprecated environment variable patterns
        deprecated_patterns = [
            ("AZURE_OPENAI_KEY", "Use managed identity instead of API keys"),
            ("AZURE_AI_SEARCH_KEY", "Use managed identity instead of API keys"),
            ("Azure_Document_Intelligence_Key", "Use managed identity instead of API keys"),
        ]

        for deprecated_var, message in deprecated_patterns:
            if os.environ.get(deprecated_var):
                warnings.append(
                    f"⚠️ Configuration '{deprecated_var}' is set but deprecated. {message}"
                )

        is_valid = len(errors) == 0
        return ValidationResult(is_valid=is_valid, errors=errors, warnings=warnings)

    @staticmethod
    def validate_and_log(config_requirements: Dict[str, Dict], logger_instance: logging.Logger = None) -> bool:
        """
        Validate configuration and log results.

        Args:
            config_requirements: Configuration requirements dictionary
            logger_instance: Logger to use (defaults to module logger)

        Returns:
            True if validation passed, False otherwise

        Raises:
            ValueError: If validation fails
        """
        log = logger_instance or logger

        result = ConfigValidator.validate_azure_config(config_requirements)

        # Log warnings
        for warning in result.warnings:
            log.warning(warning)

        # Log errors
        if not result.is_valid:
            log.error("❌ Configuration validation failed:")
            for error in result.errors:
                log.error(f"  - {error}")
            raise ValueError(
                f"Configuration validation failed with {len(result.errors)} error(s). "
                "Please fix the configuration issues above."
            )

        log.info("✅ Configuration validation passed")
        return True


# Pre-defined configuration schemas for common scenarios

RESEARCHER_AGENT_CONFIG = {
    "AZURE_AI_SEARCH_ENDPOINT": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure AI Search",
    },
    "AZURE_AI_SEARCH_INDEX_NAME": {
        "required": True,
        "type": "string",
        "min_length": 1,
        "max_length": 128,
    },
    "AZURE_OPENAI_ENDPOINT": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure OpenAI",
    },
    "Azure_OpenAI_Embedding_Deployment_Name": {
        "required": True,
        "type": "string",
        "min_length": 1,
    },
    "AZURE_AI_PROJECT_ENDPOINT": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure AI Project",
    },
    "AZURE_AISEARCH_FUNCTION_TOOL_URI": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure Function Tool",
    },
}

DATA_PIPELINE_CONFIG = {
    "Azure_Document_Intelligence_Endpoint": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure Document Intelligence",
    },
    "AZURE_OPENAI_ENDPOINT": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure OpenAI",
    },
    "AZURE_AI_SEARCH_ENDPOINT": {
        "required": True,
        "type": "endpoint",
        "service_name": "Azure AI Search",
    },
    "AZURE_AI_SEARCH_INDEX_NAME": {
        "required": True,
        "type": "string",
        "min_length": 1,
    },
    "Azure_OpenAI_Embedding_Deployment_Name": {
        "required": True,
        "type": "string",
        "min_length": 1,
    },
    "STORAGE_ACCOUNT_NAME": {
        "required": True,
        "type": "string",
        "min_length": 3,
        "max_length": 24,
    },
    "Azure_Blob_output_container_name": {
        "required": True,
        "type": "string",
        "min_length": 3,
    },
    "Azure_Blob_input_container_name": {
        "required": True,
        "type": "string",
        "min_length": 3,
    },
}
