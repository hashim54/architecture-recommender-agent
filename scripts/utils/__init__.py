"""
Shared utilities for secure Azure service connections.

This module provides:
- SecretsManager: Secure secrets retrieval from Azure Key Vault
- ConfigValidator: Configuration validation and security checks
"""

from .secrets_manager import SecretsManager, get_secrets_manager, get_secret
from .config_validator import ConfigValidator, ValidationResult

__all__ = [
    "SecretsManager",
    "get_secrets_manager",
    "get_secret",
    "ConfigValidator",
    "ValidationResult",
]
