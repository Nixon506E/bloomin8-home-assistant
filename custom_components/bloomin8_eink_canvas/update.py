"""Firmware updates for BLOOMIN8 frames."""
from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import hashlib
from io import BytesIO
import json
import logging
import re
import tarfile
from typing import Any
from urllib.parse import quote

import aiohttp
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EinkCanvasConfigEntry
from .const import DOMAIN, firmware_version, normalize_bt_mac
from .media_input import read_bounded

SCAN_INTERVAL = timedelta(days=1)
_BUCKET = "https://firebasestorage.googleapis.com/v0/b/bloomin8-release.appspot.com/o"
# The two 13.3-inch generations have the same resolution and separate releases.
_SCREEN_TRACK = {
    "EL073TF1": "073",
    "EL100UF1": "100",
    "EL133UF1": "133",
    "HT133A01": "133C5",
    "EL133UF3": "133C5",
    "EL285TW2": "285",
}
_VERSION = r"(\d{1,9}\.\d{1,9}\.\d{1,9})"
_RELEASE = {
    "073": re.compile(_VERSION + r"_b\d+\.bin"),
    "100": re.compile(r"bloomin8_10_ota_" + _VERSION + r"\.zip"),
    "133": re.compile(r"(?:bloomin8_133_v)?" + _VERSION + r"_b\d+\.bin"),
    "133C5": re.compile(r"bloomin8_133_ota_" + _VERSION + r"\.zip"),
    "285": re.compile(r"(?:bloomin8_(?:285|28\.5)_ota_|ota)" + _VERSION + r"\.tar"),
}
_LOGGER = logging.getLogger(__name__)


PARALLEL_UPDATES = 1
_MAX_PACKAGE_BYTES = 8 * 1024 * 1024


def _validate_package(data: bytes, checksum: str, version: str) -> None:
    digest = hashlib.md5(data, usedforsecurity=False).digest()
    if base64.b64encode(digest).decode() != checksum:
        raise ValueError("Firmware checksum mismatch")
    expected = {"ota/AB0128.5.bin", "ota/AB0128.5_p4.bin", "ota/rdts.bin"}
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
        for member in archive:
            if member.name not in expected or not member.isfile() or not member.size:
                raise ValueError("Unexpected firmware component")
            expected.remove(member.name)
            if member.name == "ota/rdts.bin":
                continue
            # ESP application descriptors identify the version and project in fixed fields.
            header = data[member.offset_data:member.offset_data + 112]
            project = member.name.removeprefix("ota/").removesuffix(".bin")
            if (
                header[:1] != b"\xe9"
                or header[48:80].rstrip(b"\0") != version.encode()
                or header[80:112].rstrip(b"\0") != project.encode()
            ):
                raise ValueError("Firmware does not match the release")
    if expected:
        raise ValueError("Missing firmware component")


async def _download_package(hass: HomeAssistant, name: str, version: str) -> bytes:
    session = async_get_clientsession(hass)
    url = f"{_BUCKET}/{quote(name, safe='')}"
    async with asyncio.timeout(60):
        async with session.get(
            url, allow_redirects=False, auto_decompress=False, headers={"Accept-Encoding": "identity"},
        ) as response:
            if response.status != 200:
                raise ValueError("Firmware metadata unavailable")
            meta = json.loads(await read_bounded(response))
        if (
            not isinstance(meta, dict) or meta.get("name") != name
            or meta.get("bucket") != "bloomin8-release.appspot.com"
            or not isinstance(meta.get("generation"), str)
            or not isinstance(meta.get("md5Hash"), str)
        ):
            raise ValueError("Unexpected firmware metadata")
        params = {"alt": "media", "generation": meta["generation"]}
        async with session.get(
            url, params=params, allow_redirects=False, auto_decompress=False,
            headers={"Accept-Encoding": "identity"},
        ) as response:
            if response.status != 200:
                raise ValueError("Firmware download failed")
            data = await read_bounded(response, _MAX_PACKAGE_BYTES)
    await hass.async_add_executor_job(_validate_package, data, meta["md5Hash"], version)
    return data


async def async_setup_entry(
    hass: HomeAssistant, entry: EinkCanvasConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    runtime = entry.runtime_data

    added = False

    @callback
    def add_when_identified() -> None:
        nonlocal added
        info = runtime.coordinator.data or {}
        if not added and (track := _SCREEN_TRACK.get(info.get("screen_model", ""))):
            added = True
            async_add_entities([FrameFirmware(entry, track)], update_before_add=True)

    entry.async_on_unload(runtime.coordinator.async_add_listener(add_when_identified))
    add_when_identified()


class FrameFirmware(UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_translation_key = "firmware"
    _attr_release_url = "https://support.bloomin8.com/hc/en-us/articles/13924709138831-Download-Firmware"
    _package: str | None = None

    def __init__(self, entry: EinkCanvasConfigEntry, track: str) -> None:
        self._track = track
        self._runtime = entry.runtime_data
        frame_id = self._runtime.frame_id
        self._attr_unique_id = f"eink_display_{frame_id}_firmware_update"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, frame_id)})

    @property
    def supported_features(self) -> UpdateEntityFeature:
        info = self._runtime.coordinator.data or {}
        if (
            self._track == "285" and info.get("board_model") == "AB0128.5"
            and info.get("screen_model") == "EL285TW2"
            and firmware_version(self.installed_version) >= (0, 3, 1)
            and normalize_bt_mac(self._runtime.frame_id)
        ):
            return UpdateEntityFeature.INSTALL
        return UpdateEntityFeature(0)

    @property
    def installed_version(self) -> str | None:
        return (self._runtime.coordinator.data or {}).get("version")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._runtime.coordinator.async_add_listener(self.async_write_ha_state))

    async def async_update(self) -> None:
        session = async_get_clientsession(self.hass)
        prefix = f"eink_frame_ota/{self._track}/"
        params = {"prefix": prefix}
        releases: dict[str, str] = {}
        tokens: set[str] = set()
        try:
            async with asyncio.timeout(20):
                while True:
                    async with session.get(
                        _BUCKET, params=params, allow_redirects=False, auto_decompress=False,
                        headers={"Accept-Encoding": "identity"},
                    ) as response:
                        response.raise_for_status()
                        if response.status != 200:
                            raise ValueError("Unexpected catalog status")
                        page = json.loads(await read_bounded(response))
                    if not isinstance(page, dict) or not isinstance(page.get("items", []), list):
                        raise ValueError("Invalid firmware catalog")
                    for obj in page.get("items", []):
                        if not isinstance(obj, dict) or not isinstance(name := obj.get("name"), str):
                            continue
                        if name.startswith(prefix) and (match := _RELEASE[self._track].fullmatch(name[len(prefix):])):
                            releases[match[1]] = name
                    if "nextPageToken" not in page:
                        break
                    token = page["nextPageToken"]
                    if not isinstance(token, str) or not token or token in tokens:
                        raise ValueError("Invalid catalog page token")
                    tokens.add(token)
                    params["pageToken"] = token
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as err:
            if self._attr_available:
                _LOGGER.warning("Firmware catalog unavailable: %s", err)
            self._attr_available = False
            return
        if not self._attr_available:
            _LOGGER.info("Firmware catalog connection restored")
        self._attr_available = True
        self._attr_latest_version = max(releases, key=firmware_version, default=None)
        self._package = releases.get(self._attr_latest_version or "")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        target = self.latest_version
        package = self._package
        library = self._runtime.library
        if (
            not self.supported_features or library is None or not self.available
            or not package or not target or version not in (None, target) or backup
            or firmware_version(target) <= firmware_version(self.installed_version)
        ):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_unavailable")
        try:
            data = await _download_package(self.hass, package, target)
        except (aiohttp.ClientError, TimeoutError, ValueError, tarfile.TarError, RecursionError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_download") from err

        coordinator = self._runtime.coordinator
        # Uploading media or changing playback can interrupt the display controller update.
        async with library._lock, coordinator._playlist_lock:
            await self._runtime.api_client.async_install_firmware(
                package.rsplit("/", 1)[1], data, target, coordinator.async_set_updated_data
            )
