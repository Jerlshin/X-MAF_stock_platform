"""Component configuration modules."""

from investment_research.platform.settings.india_provider import IndiaDataSettings, load_india_data_settings
from investment_research.platform.settings.storage import StorageSettings, load_storage_settings

__all__ = [
    "IndiaDataSettings",
    "StorageSettings",
    "load_india_data_settings",
    "load_storage_settings",
]
