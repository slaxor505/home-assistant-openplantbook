import errno
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_CLIENT_ID, CONF_CLIENT_SECRET

from custom_components.openplantbook import InvalidAuth
from custom_components.openplantbook.const import (
    ATTR_IMAGE,
    ATTR_SPECIES,
    DOMAIN,
    FLOW_DOWNLOAD_IMAGES,
    FLOW_DOWNLOAD_PATH,
    OPB_DISPLAY_PID,
    OPB_PID,
    OPB_SERVICE_GET,
)

from .ha_common import AiohttpClientMocker, MockConfigEntry


@pytest.mark.asyncio
async def test_get_service_handles_permission_error_from_api(hass):
    api = AsyncMock()
    api.async_plant_detail_get = AsyncMock(
        side_effect=PermissionError("Authentication failed")
    )

    with patch("custom_components.openplantbook.OpenPlantBookApi", return_value=api):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_CLIENT_ID: "client", CONF_CLIENT_SECRET: "secret"},
            options={},
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

    with pytest.raises(InvalidAuth):
        await hass.services.async_call(
            DOMAIN,
            OPB_SERVICE_GET,
            {ATTR_SPECIES: "capsicum annuum"},
            blocking=True,
        )

    assert "capsicum annuum" not in hass.data[DOMAIN][ATTR_SPECIES]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "write_error",
    [
        PermissionError("no permission"),
        OSError(errno.ENOSPC, "No space left on device"),
    ],
    ids=["permission", "disk_full"],
)
async def test_get_service_handles_permission_error_when_writing_image(
    hass, tmp_path, aioclient_mock: AiohttpClientMocker, write_error
):
    """A failed image write keeps the remote URL, removes the partial file and still creates the entity."""
    plant_data = {
        OPB_PID: "capsicum annuum",
        OPB_DISPLAY_PID: "Capsicum annuum",
        ATTR_IMAGE: "https://example.com/capsicum.jpg",
    }

    api = AsyncMock()
    api.async_plant_detail_get = AsyncMock(return_value=plant_data)

    aioclient_mock.get(
        "https://example.com/capsicum.jpg",
        content=b"image",
        headers={"Content-Type": "image/jpeg"},
    )

    # The integration writes images via Path.open(), so patch that (not the
    # built-in open). Only fail the image write itself, letting unrelated
    # Path.open() calls during setup work normally.
    real_path_open = Path.open
    write_attempts = []

    def fake_path_open(self, *args, **kwargs):
        if str(self).endswith("capsicum.jpg"):
            write_attempts.append(str(self))
            # Leave a partial file behind, like a write that fails midway
            with real_path_open(self, "wb") as partial:
                partial.write(b"par")
            raise write_error
        return real_path_open(self, *args, **kwargs)

    with (
        patch("custom_components.openplantbook.OpenPlantBookApi", return_value=api),
        patch("custom_components.openplantbook.Path.open", new=fake_path_open),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_CLIENT_ID: "client", CONF_CLIENT_SECRET: "secret"},
            options={
                FLOW_DOWNLOAD_IMAGES: True,
                FLOW_DOWNLOAD_PATH: str(tmp_path),
            },
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)

        response = await hass.services.async_call(
            DOMAIN,
            OPB_SERVICE_GET,
            {ATTR_SPECIES: "capsicum annuum"},
            blocking=True,
            return_response=True,
        )

    assert response[OPB_PID] == "capsicum annuum"
    state = hass.states.get("openplantbook.capsicum_annuum")
    assert state is not None
    assert state.attributes[ATTR_IMAGE] == "https://example.com/capsicum.jpg"
    assert write_attempts == [str(tmp_path / "capsicum.jpg")]
    assert not (tmp_path / "capsicum.jpg").exists()
