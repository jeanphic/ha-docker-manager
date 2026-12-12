"""Update platform for Docker Manager."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, ICON_UPDATE, HA_CONTAINER_NAMES
from .coordinator import DockerCoordinator
from .entity import DockerContainerEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: DockerCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities = [
        DockerContainerUpdate(coordinator, name)
        for name in coordinator.data or {}
    ]
    async_add_entities(entities)

    def _handle_update() -> None:
        new = []
        existing_ids = {e.unique_id for e in entities}
        for name in coordinator.data or {}:
            uid = f"{coordinator.entry_id}_{name}_update"
            if uid not in existing_ids:
                new.append(DockerContainerUpdate(coordinator, name))
        if new:
            async_add_entities(new)
            for e in new:
                entities.append(e)

    coordinator.async_add_listener(_handle_update)


class DockerContainerUpdate(DockerContainerEntity, UpdateEntity):
    """Update entity for a Docker container image."""

    _attr_icon = ICON_UPDATE
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    _attr_auto_update = False

    def __init__(self, coordinator: DockerCoordinator, container_name: str) -> None:
        super().__init__(coordinator, container_name)
        self._attr_unique_id = f"{coordinator.entry_id}_{container_name}_update"
        self._attr_name = "Update"
        self._in_progress: bool | int = False
        self._step_label: str = ""
        self._install_lock = False

    @property
    def title(self) -> str:
        data = self.container_data
        return data.image if data else self._container_name

    @property
    def installed_version(self) -> str | None:
        data = self.container_data
        if not data:
            return None
        return data.local_digest[:12] if data.local_digest else "local"

    @property
    def latest_version(self) -> str | None:
        data = self.container_data
        if not data:
            return None
        if not data.update_available:
            return self.installed_version
        return data.latest_digest[:12] if data.latest_digest else "latest"

    @property
    def in_progress(self) -> bool | int:
        return self._in_progress

    @property
    def release_summary(self) -> str | None:
        if self._step_label:
            return self._step_label
        data = self.container_data
        if not data:
            return None
        if data.last_update_check:
            return f"Last checked: {data.last_update_check.strftime('%Y-%m-%d %H:%M')}"
        return "Click 'Check for Update' to verify."

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.container_data
        if not data:
            return {}
        return {
            "image": data.image,
            "local_digest": data.local_digest,
            "remote_digest": data.latest_digest,
            "update_available": data.update_available,
            "last_check": (
                data.last_update_check.isoformat()
                if data.last_update_check else None
            ),
        }

    async def _set_step(self, percent: int, label: str) -> None:
        self._in_progress = percent
        self._step_label = label
        self.async_write_ha_state()

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Pull latest image and recreate the container."""
        if self._container_name.lower() in HA_CONTAINER_NAMES:
            _LOGGER.warning("Refusing to update HA container '%s'", self._container_name)
            return

        if self.coordinator.is_self_proxy_container(self._container_name):
            raise HomeAssistantError(
                f"Cannot update '{self._container_name}' through itself over TCP/HTTP; "
                "update it directly on the host (docker compose pull && docker compose up -d)."
            )

        if self._install_lock:
            _LOGGER.warning(
                "Update already in progress for %s — ignoring duplicate call",
                self._container_name,
            )
            return

        self._install_lock = True
        try:
            await self._set_step(10, "⏳ Pulling image...")
            await self.coordinator.async_update_container(
                self._container_name,
                progress_callback=self._set_step,
            )
            # Mark update as completed
            cdata = self.coordinator.get_container_data(self._container_name)
            if cdata:
                cdata.update_available = False
                cdata.local_digest = cdata.latest_digest
            await self._set_step(100, "✅ Update complete")
            await asyncio.sleep(1.5)

        except HomeAssistantError:
            raise
        except Exception as err:
            _LOGGER.error("Update failed for %s: %s", self._container_name, err)
            raise HomeAssistantError(
                f"Update failed for {self._container_name}: {err}"
            ) from err

        finally:
            self._in_progress = False
            self._step_label = ""
            self._install_lock = False
            self.async_write_ha_state()
