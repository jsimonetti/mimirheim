"""Shared MQTT infrastructure for mimirheim input helper daemons.

Provides:
- ``MqttConfig``: canonical broker connection config model (shared by all helpers).
- ``HomeAssistantConfig``: optional HA discovery config model.
- ``HelperDaemon``: abstract base class that handles paho setup, TLS, auth,
  trigger subscription, debouncing, HA birth message handling, and discovery.
- ``publish_trigger_discovery``: publish a single HA button entity for a tool.
- ``open_meteo_http.RetryingSession``: retrying aiohttp session for helpers
  that call Open-Meteo. Import the submodule directly; it needs ``aiohttp``,
  which is not a core dependency, so this package does not import it.
"""
