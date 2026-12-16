import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import discord
import pytest

from cogs.escalation import can_configure
from db import _snapshot_from_json, get_snapshot, open_db, save_feed_snapshot, save_override
from division2bot.snapshot import (
    FEED_URL,
    loot_date,
    override_snapshot,
    parse_target_loot,
    render_snapshot_text,
    snapshot_changed,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_current_fixture() -> None:
    snapshot = parse_target_loot(_read("target-loot-current.txt"))
    assert snapshot is not None
    assert snapshot.date == "2026-11-22"
    assert len(snapshot.missions) == 5
    assert snapshot.missions[0].mission == "The Art Museum"
    assert snapshot.missions[0].loot == "Umbra Initiative"
    assert snapshot.missions[4].loot == "Grupo Sombra S.A."
    assert snapshot.weapon_cache == "Assault Rifles"
    assert snapshot.gear_cache == "Masks"
    assert snapshot.source == "ProtoTrack.gg"
    assert snapshot.talent_schematics == ()
    assert snapshot.attribute_schematics == ()


def test_parse_live_feed_with_schematic_sections() -> None:
    text = _read("target-loot-2026-12-15.txt")
    snapshot = parse_target_loot(text)
    assert snapshot is not None
    assert snapshot.date == "2026-12-15"
    assert snapshot.updated == "2026-12-15 09:01"
    assert snapshot.source == "ProtoTrack.gg"
    assert [(item.mission, item.loot) for item in snapshot.missions] == [
        ("Pathway Park", "Grupo Sombra S.A."),
        ("Camp White Oak", "Ortiz: Reficere"),
        ("Grand Washington Hotel", "Empress International"),
        ("Jefferson Trade Center", "Core Strength"),
        ("Federal Emergency Bunker", "Backpack"),
    ]
    assert snapshot.weapon_cache == "LMGs"
    assert snapshot.gear_cache == "Holsters"
    assert snapshot.talent_schematics == (
        "Submachine Gun Talent Schematic",
        "Backpack Talent Schematic",
    )
    assert snapshot.attribute_schematics == (
        "Advanced Gear Schematic",
        "Experimental Group B Schematic",
    )
    crlf = parse_target_loot(text.replace("\n", "\r\n"))
    assert crlf is not None
    assert crlf.missions == snapshot.missions
    assert crlf.talent_schematics == snapshot.talent_schematics

    again = parse_target_loot(render_snapshot_text(snapshot))
    assert again is not None
    assert again.missions == snapshot.missions
    assert again.weapon_cache == snapshot.weapon_cache
    assert again.gear_cache == snapshot.gear_cache
    assert again.talent_schematics == snapshot.talent_schematics
    assert again.attribute_schematics == snapshot.attribute_schematics

    rolled_back = text.replace(
        "\nTalent Schematics:\n- Submachine Gun Talent Schematic\n- Backpack Talent Schematic\n",
        "",
    ).replace(
        "\nAttribute Schematics:\n- Advanced Gear Schematic\n- Experimental Group B Schematic\n",
        "",
    )
    legacy_shape = parse_target_loot(rolled_back)
    assert legacy_shape is not None
    assert legacy_shape.missions == snapshot.missions
    assert legacy_shape.weapon_cache == "LMGs"
    assert legacy_shape.gear_cache == "Holsters"
    assert legacy_shape.talent_schematics == ()
    assert legacy_shape.attribute_schematics == ()

    edited = parse_target_loot(
        text.replace("Submachine Gun Talent Schematic", "Rifle Talent Schematic")
    )
    assert edited is not None
    assert snapshot_changed(snapshot, edited)
    assert not snapshot_changed(snapshot, snapshot)

    override = override_snapshot(
        date=snapshot.date,
        missions=snapshot.missions,
        weapon_cache=snapshot.weapon_cache,
        gear_cache=snapshot.gear_cache,
        updated="admin",
    )
    assert override is not None
    assert override.source == "admin override"
    assert override.talent_schematics == ()
    assert override.attribute_schematics == ()
    assert override.missions == snapshot.missions


def test_incomplete_or_unknown_schematic_text_is_rejected() -> None:
    text = _read("target-loot-2026-12-15.txt")
    assert parse_target_loot(text.replace("- Backpack Talent Schematic\n", "")) is None
    assert (
        parse_target_loot(
            text.replace(
                "- Backpack Talent Schematic\n",
                "- Backpack Talent Schematic\n- Chest Talent Schematic\n",
            )
        )
        is None
    )
    assert parse_target_loot(text.replace("Talent Schematics:", "Mod Schematics:", 1)) is None
    swapped = text.replace("Talent Schematics:", "Section A:", 1).replace(
        "Attribute Schematics:", "Talent Schematics:", 1
    )
    swapped = swapped.replace("Section A:", "Attribute Schematics:", 1)
    assert parse_target_loot(swapped) is None
    assert parse_target_loot(text.replace("Source: ProtoTrack.gg\n", "")) is None


def test_changed_mission_list_should_post() -> None:
    current = parse_target_loot(_read("target-loot-current.txt"))
    nxt = parse_target_loot(_read("target-loot-next.txt"))
    assert current is not None and nxt is not None
    assert snapshot_changed(None, current)
    assert snapshot_changed(current, nxt)
    assert not snapshot_changed(current, current)
    vendor_only = parse_target_loot(
        _read("target-loot-current.txt").replace("- Gear: Masks", "- Gear: Holsters")
    )
    assert vendor_only is not None
    assert snapshot_changed(current, vendor_only)


def test_bad_feed_is_not_a_rotation() -> None:
    assert parse_target_loot("") is None
    assert parse_target_loot("<html>not a rotation</html>") is None
    broken = _read("target-loot-current.txt").replace("- Lincoln Memorial: Electrique\n", "")
    assert parse_target_loot(broken) is None
    invalid_day = _read("target-loot-current.txt").replace("Date: 2026-11-22", "Date: 2026-13-22")
    assert parse_target_loot(invalid_day) is None


def test_loot_date_uses_0800_utc() -> None:
    assert loot_date(datetime(2026, 11, 22, 8, 0, tzinfo=UTC)) == "2026-11-22"
    assert loot_date(datetime(2026, 11, 22, 7, 59, tzinfo=UTC)) == "2026-11-21"
    with pytest.raises(ValueError, match="timezone-aware"):
        loot_date(datetime(2026, 11, 22, 9, 0))


def test_feed_url_is_https_and_fixed() -> None:
    assert FEED_URL == "https://prototrack.gg/target-loot/target-loot-current.txt"


def test_override_round_trips_and_blocks_the_feed(tmp_path: Path) -> None:
    asyncio.run(_override_round_trip(tmp_path))


async def _override_round_trip(tmp_path: Path) -> None:
    current = parse_target_loot(_read("target-loot-current.txt"))
    assert current is not None
    hostile = "'; DROP TABLE snapshots; --"
    override = override_snapshot(
        date=current.date,
        missions=(
            current.missions[0],
            current.missions[1],
            current.missions[2],
            current.missions[3],
            type(current.missions[4])(current.missions[4].mission, hostile),
        ),
        weapon_cache=current.weapon_cache,
        gear_cache=current.gear_cache,
        updated="admin",
    )
    assert override is not None
    assert override.source == "admin override"
    connection = await open_db(tmp_path / "bot.sqlite")
    try:
        await save_feed_snapshot(connection, current)
        await save_override(connection, override)
        await save_feed_snapshot(connection, current)
        stored = await get_snapshot(connection, current.date)
        assert stored is not None
        snapshot, source = stored
        assert source == "override"
        assert snapshot.missions[4].loot == hostile
        cursor = await connection.execute("SELECT COUNT(*) FROM snapshots")
        row = await cursor.fetchone()
        await cursor.close()
        assert row == (1,)
    finally:
        await connection.close()


def test_feed_snapshot_stores_schematics(tmp_path: Path) -> None:
    asyncio.run(_schematic_round_trip(tmp_path))


async def _schematic_round_trip(tmp_path: Path) -> None:
    current = parse_target_loot(_read("target-loot-2026-12-15.txt"))
    assert current is not None
    connection = await open_db(tmp_path / "bot.sqlite")
    try:
        await save_feed_snapshot(connection, current)
        stored = await get_snapshot(connection, current.date)
        assert stored is not None
        snapshot, source = stored
        assert source == "feed"
        assert snapshot.missions == current.missions
        assert snapshot.weapon_cache == current.weapon_cache
        assert snapshot.gear_cache == current.gear_cache
        assert snapshot.talent_schematics == current.talent_schematics
        assert snapshot.attribute_schematics == current.attribute_schematics
    finally:
        await connection.close()


def test_old_snapshot_json_without_schematics_still_loads() -> None:
    current = parse_target_loot(_read("target-loot-current.txt"))
    assert current is not None
    payload = {
        "date": current.date,
        "rotation": current.rotation,
        "missions": [{"mission": item.mission, "loot": item.loot} for item in current.missions],
        "weapon_cache": current.weapon_cache,
        "gear_cache": current.gear_cache,
        "updated": current.updated,
        "source": current.source,
    }
    loaded = _snapshot_from_json(json.dumps(payload), current.raw)
    assert loaded.missions == current.missions
    assert loaded.weapon_cache == current.weapon_cache
    assert loaded.gear_cache == current.gear_cache
    assert loaded.talent_schematics == ()
    assert loaded.attribute_schematics == ()


def test_configure_permission_is_not_a_role_name() -> None:
    assert can_configure(discord.Permissions(manage_channels=True))
    assert can_configure(discord.Permissions(administrator=True))
    assert not can_configure(discord.Permissions(send_messages=True))
