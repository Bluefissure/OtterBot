import os
import unittest
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from backend import catalog, identity
from backend.config import Settings
from backend.database import Base, make_engine


WORLD_PK = 5_000_000_001


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
class IdentityPostgresTests(unittest.TestCase):
    def setUp(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        # Closing the connection rolls back the schema and all test data together.
        self.db = self.enterContext(engine.connect())
        schema = f"identity_{uuid4().hex}"
        self.db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        self.db.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
        Base.metadata.create_all(self.db)
        self.db.execute(insert(catalog.World).values(
            id=WORLD_PK, name="测试", area_id=1, group_id=2, alter_names="[]", world_id=1044
        ))

    def test_qq_subjects_are_unique_only_in_their_issuer_and_kind(self):
        user = insert(identity.User).returning(identity.User.id)
        first = self.db.scalar(user)
        second = self.db.scalar(user)
        self.assertIsInstance(first, UUID)
        self.assertNotEqual(first, second)
        binding = identity.QQIdentity
        link = insert(binding).values(kind="connect", issuer="app", subject="abc", user_id=first)
        self.db.execute(link)
        self.db.execute(link.values(kind="private_bot", user_id=second))
        self.db.execute(link.values(issuer="another", user_id=second))
        for invalid in (link.values(user_id=second), link.values(subject="second"), link.values(kind="unknown")):
            with self.assertRaises(IntegrityError), self.db.begin_nested():
                self.db.execute(invalid)
        self.assertEqual(self.db.scalar(select(binding.user_id).where(binding.kind == "private_bot")), second)
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(delete(identity.User).where(identity.User.id == first))

    def test_union_lookups_require_matching_scope(self):
        user = insert(identity.User).returning(identity.User.id)
        first, second = self.db.scalar(user), self.db.scalar(user)
        binding = identity.QQIdentity
        link = insert(binding).values(kind="union", issuer="one", subject="U_1", user_id=first)
        self.db.execute(link)
        self.db.execute(link.values(issuer="two", user_id=second))
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(link.values(user_id=second))
        lookup = binding.by_union_openid("one", "U_1").with_only_columns(binding.user_id)
        self.assertEqual(self.db.scalars(lookup).all(), [first])

        group = identity.OfficialGroup
        add = insert(group).values(group_openid="AB" * 16, union_group_openid="G_1")
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(add.values(app_id="missing"))
        self.db.execute(add.values(app_id="a", union_issuer="one", owner_union_openid="U_1"))
        self.db.execute(add.values(app_id="b", union_issuer="one"))
        self.db.execute(add.values(app_id="c", union_issuer="two"))
        lookup_groups = group.by_union_group_openid("one", "G_1").with_only_columns(group.app_id)
        self.assertCountEqual(self.db.scalars(lookup_groups).all(), ["a", "b"])
        owners = select(group.app_id).where(group.union_issuer == "one", group.owner_union_openid == "U_1")
        self.assertEqual(self.db.scalars(owners).all(), ["a"])

    def test_bot_union_matches_only_linked_website_openid(self):
        create = insert(identity.User).returning(identity.User.id)
        first, second = self.db.scalar(create), self.db.scalar(create)
        link = insert(identity.QQIdentity).values(kind="connect", issuer="web", subject="X", user_id=first)
        self.db.execute(link)
        self.db.execute(link.values(issuer="other", user_id=second))

        def resolve(app, **author):
            return self.db.scalar(identity.website_user_for_bot_author(
                linked_connect_app_id=app, author=author,
            ))

        self.assertEqual(resolve("web", union_openid="X", member_openid="Z"), first)
        self.assertEqual(resolve("other", union_openid="X", user_openid="Z"), second)
        self.assertIsNone(resolve(None, union_openid="X"))
        self.assertIsNone(resolve("unknown", union_openid="X"))
        self.assertIsNone(resolve("web", unionid="X", user_openid="X", member_openid="X"))
        self.db.execute(link.values(kind="union", user_id=second))
        self.assertIsNone(resolve("web", union_openid="X"))

    def test_optional_number_is_not_an_identity(self):
        user_id = self.db.scalar(insert(identity.User).returning(identity.User.id))
        record = identity.QQNumberRecord
        self.assertIsNone(self.db.scalar(select(record.user_id)))
        self.db.execute(insert(record).values(user_id=user_id, qq_number="123456"))
        self.assertIsNone(self.db.scalar(identity.website_user_for_bot_author(
            linked_connect_app_id="web", author={"union_openid": "123456"},
        )))
        self.db.execute(delete(identity.User).where(identity.User.id == user_id))
        self.assertIsNone(self.db.scalar(select(record.user_id)))

    def test_official_push_requires_opt_in_and_protects_subscribed_world(self):
        group = identity.OfficialGroup
        subscription = identity.HuntSubscription
        self.assertIsNone(self.db.scalar(select(group.id)))
        self.assertIsNone(self.db.scalar(select(subscription.enabled)))
        add = insert(group).values(app_id="app", group_openid="AB" * 16).returning(group.id)
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(add.values(group_openid="00123"))
        group_id = self.db.scalar(add)
        self.db.execute(add.values(app_id="other"))
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(add)
        subscribe = insert(subscription).values(official_group_id=group_id, world_id=WORLD_PK, rank="S")
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(subscribe.values(world_id=1044))
        self.db.execute(subscribe)
        self.assertIs(self.db.scalar(select(subscription.enabled)), False)
        self.db.execute(update(subscription).values(enabled=True))
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(delete(catalog.World))
        self.assertIs(self.db.scalar(select(subscription.enabled)), True)
