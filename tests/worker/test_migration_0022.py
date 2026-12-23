"""Migration 0022's VOD tags, up and down, in one transaction that's rolled back (needs the dev DB)."""

import sqlalchemy as sa

from .helpers import load_migration, run_migration

m0022 = load_migration("0022_tag_model.py")

ROWS = {  # id: (tags, synthetic)
    "test-0022-real": (["compilation"], None),
    "test-0022-made": (["compilation", "complete"], '{"by": "test"}'),
    "test-0022-auto": ([], '{"auto": {}}'),
}


def _tags(conn: sa.Connection) -> dict[str, list[str]]:
    rows = conn.execute(sa.text("SELECT id, tags FROM vods WHERE id LIKE 'test-0022-%'"))
    return {i: sorted(t) for i, t in rows}


def _check(conn: sa.Connection) -> None:
    for vod_id, (tags, synthetic) in ROWS.items():
        conn.execute(
            sa.text(
                'INSERT INTO vods (id, platform, title, "createdAt", "updatedAt", tags, synthetic)'
                " VALUES (:id, 'twitch', 't', now(), now(), :tags, CAST(:syn AS jsonb))"
            ),
            {"id": vod_id, "tags": tags, "syn": synthetic},
        )
    m0022.upgrade()
    assert _tags(conn) == {
        "test-0022-real": ["playthroughs", "vods"],
        "test-0022-made": ["complete", "playthroughs"],
        "test-0022-auto": ["compilation"],
    }
    m0022.downgrade()
    assert _tags(conn) == {
        "test-0022-real": ["compilation", "playthroughs", "vods"],
        "test-0022-made": ["compilation", "complete", "playthroughs"],
        "test-0022-auto": ["compilation"],
    }


async def test_compilation_only_stays_on_auto_and_comes_back_on_downgrade(db):
    await run_migration(db, _check)
