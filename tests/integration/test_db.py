"""Tests of the database layer (#71) against a real PostgreSQL.

They need a disposable database loaded with sql/schema.sql, given in
FLATPULSE_TEST_DATABASE_URL: every test empties its tables. The CI provides one
(#141, `.github/workflows/ci.yml`); without the variable they are skipped. Locally,
with docker compose:

    docker compose exec postgres createdb -U flatpulse flatpulse_test
    docker compose exec -T postgres psql -U flatpulse flatpulse_test < sql/schema.sql
    FLATPULSE_TEST_DATABASE_URL=postgresql://flatpulse:<POSTGRES_PASSWORD>@localhost:5432/flatpulse_test \
        python -m unittest tests.integration.test_db
"""

import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from flatpulse import db
from flatpulse.common.models import Listing, PropertyType

TEST_DATABASE_URL = os.environ.get("FLATPULSE_TEST_DATABASE_URL", "")
SOURCES_SEED = Path(__file__).parents[2] / "sql" / "sources.sql"
LISTING = Listing(
    external_id="12345",
    external_url="https://www.naef.ch/louer/appartements/geneve/12345",
    title="Appartement de 3½ pièces à Plainpalais",
    property_type=PropertyType.APARTMENT,
    price_chf=185000,
    nb_rooms=3.5,
    surface_m2=71.5,
    floor=0,
    city="Genève",
    canton="GE",
    postal_code="1205",
    images=("https://www.naef.ch/img/12345-1.jpg",),
)


@unittest.skipUnless(
    TEST_DATABASE_URL, "Set FLATPULSE_TEST_DATABASE_URL to a disposable database"
)
class TestDatabaseLayer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await db.open_pool(TEST_DATABASE_URL)
        self.addAsyncCleanup(db.close_pool)
        async with db.get_pool().connection() as conn:
            await conn.execute(
                "TRUNCATE notifications, search_profiles, users, listings, sources "
                "RESTART IDENTITY CASCADE"
            )
            await conn.execute(
                "INSERT INTO sources (name, slug, base_url, scraper_class) "
                "VALUES ('Naef', 'naef', 'https://www.naef.ch', 'NaefScraper')"
            )

    async def test_insert_listing_twice_updates_the_same_row(self) -> None:
        first_id = await db.insert_listing(LISTING, source_slug="naef")
        cheaper = Listing(
            external_id=LISTING.external_id,
            external_url=LISTING.external_url,
            title=LISTING.title,
            property_type=PropertyType.APARTMENT,
            price_chf=175000,
        )
        second_id = await db.insert_listing(cheaper, source_slug="naef")

        self.assertGreater(first_id, 0)
        self.assertEqual(first_id, second_id)
        async with db.get_pool().connection() as conn:
            cursor = await conn.execute(
                "SELECT price_chf, fingerprint, property_type FROM listings"
            )
            rows = await cursor.fetchall()
        self.assertEqual(
            rows,
            [
                {
                    "price_chf": 175000,
                    "fingerprint": cheaper.fingerprint,
                    "property_type": "apartment",
                }
            ],
        )

    async def test_schema_accepts_every_property_type(self) -> None:
        """The CHECK of `listings.property_type` lists the values of PropertyType.

        The enum and the SQL list are written twice; a type added to the enum
        only would be refused by the base at the first such listing.
        """
        for property_type in PropertyType:
            with self.subTest(property_type=property_type):
                listing = replace(
                    LISTING,
                    external_id=property_type.value,
                    property_type=property_type,
                )
                await db.insert_listing(listing, source_slug="naef")

    async def test_insert_listing_unknown_source_raises(self) -> None:
        with self.assertRaises(LookupError):
            await db.insert_listing(LISTING, source_slug="inconnue")

    async def test_get_active_profiles_excludes_inactive(self) -> None:
        user_id = await db.upsert_user(111, "alice@example.ch", "fr")
        await db.insert_profile(user_id, {"name": "Carouge", "cities": ["Carouge"]})
        await db.insert_profile(user_id, {"name": "Onex", "max_price": 200000})
        inactive_id = await db.insert_profile(user_id, {"name": "Ancien"})
        async with db.get_pool().connection() as conn:
            await conn.execute(
                "UPDATE search_profiles SET is_active = FALSE WHERE id = %s",
                (inactive_id,),
            )

        profiles = await db.get_active_profiles()

        by_name = {p["name"]: p for p in profiles}
        self.assertEqual(sorted(by_name), ["Carouge", "Onex"])
        self.assertEqual({p["user_plan"] for p in profiles}, {"free"})
        self.assertEqual(by_name["Carouge"]["cities"], ["Carouge"])

    async def test_get_active_profiles_excludes_inactive_users(self) -> None:
        user_id = await db.upsert_user(222, None, "fr")
        await db.insert_profile(user_id, {"name": "Lancy"})
        async with db.get_pool().connection() as conn:
            await conn.execute(
                "UPDATE users SET is_active = FALSE WHERE id = %s", (user_id,)
            )

        self.assertEqual(await db.get_active_profiles(), [])

    async def test_upsert_user_keeps_id_and_email(self) -> None:
        first_id = await db.upsert_user(333, "bob@example.ch", "fr")
        second_id = await db.upsert_user(333, None, "de")

        self.assertEqual(first_id, second_id)
        async with db.get_pool().connection() as conn:
            cursor = await conn.execute("SELECT email, lang FROM users")
            self.assertEqual(
                await cursor.fetchall(), [{"email": "bob@example.ch", "lang": "de"}]
            )

    async def test_notifications_dedup_and_count(self) -> None:
        user_id = await db.upsert_user(444, None, "fr")
        profile_id = await db.insert_profile(user_id, {"name": "Genève"})
        listing_id = await db.insert_listing(LISTING, source_slug="naef")
        hour_ago = datetime.now(UTC) - timedelta(hours=1)

        self.assertFalse(
            await db.check_notification_exists(user_id, listing_id, "telegram")
        )
        for _ in range(2):
            await db.insert_notification(
                user_id, listing_id, profile_id, "telegram", 87.5
            )

        self.assertTrue(
            await db.check_notification_exists(user_id, listing_id, "telegram")
        )
        self.assertFalse(
            await db.check_notification_exists(user_id, listing_id, "email")
        )
        self.assertEqual(await db.count_notifications_since(user_id, hour_ago), 1)
        self.assertEqual(
            await db.count_notifications_since(user_id, datetime.now(UTC)), 0
        )


@unittest.skipUnless(
    TEST_DATABASE_URL, "Set FLATPULSE_TEST_DATABASE_URL to a disposable database"
)
class TestSourceRegistry(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await db.open_pool(TEST_DATABASE_URL)
        self.addAsyncCleanup(db.close_pool)
        async with db.get_pool().connection() as conn:
            await conn.execute(
                "TRUNCATE notifications, search_profiles, users, listings, sources "
                "RESTART IDENTITY CASCADE"
            )

    async def test_seed_creates_the_mvp_sources(self) -> None:
        """Read content from sql/sources.sql, send it twice and check no duplicates."""
        sql_file = SOURCES_SEED.read_text()
        async with db.get_pool().connection() as conn:
            await conn.execute(sql_file)
            await conn.execute(sql_file)

        sources = await db.get_active_sources()

        self.assertEqual(len(sources), 3)
        rpm_by_slug = {source.slug: source.rate_limit_rpm for source in sources}
        self.assertEqual(rpm_by_slug, {"naef": 10, "burger": 4, "comptoir": 6})

    async def test_schema_rejects_non_positive_rpm(self) -> None:
        """Reject a zero or negative rate or poll interval, as `TokenBucket` does."""
        sql = (
            "INSERT INTO sources (slug, name, base_url, scraper_class, "
            "poll_interval_s, rate_limit_rpm) "
            "VALUES ('test', 'Test', 'https://www.naef.ch', 'TestScraper', %s, %s)"
        )
        for poll_interval_s, rate_limit_rpm in ((120, 0), (120, -1), (0, 10), (-1, 10)):
            with (
                self.subTest(poll_interval_s=poll_interval_s, rpm=rate_limit_rpm),
                self.assertRaises(psycopg.errors.CheckViolation),
            ):
                async with db.get_pool().connection() as conn:
                    await conn.execute(sql, (poll_interval_s, rate_limit_rpm))

    async def test_get_active_sources_excludes_inactive(self) -> None:
        """Load the seed and exclude inactive sources."""
        sql = "UPDATE sources SET is_active = FALSE WHERE slug = 'burger'"
        async with db.get_pool().connection() as conn:
            await conn.execute(SOURCES_SEED.read_text())
            await conn.execute(sql)
        sources = await db.get_active_sources()
        self.assertEqual({source.slug for source in sources}, {"naef", "comptoir"})
