import copy
import multiprocessing
import hashlib
import importlib
import json
import os
import pickle
import random
import string
import threading
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, List, Tuple
from unittest import mock

import pyxid

ID = pyxid.ID
NilID = pyxid.NilID
new = pyxid.new
new_with_time = pyxid.new_with_time
from_string = pyxid.from_string
from_bytes = pyxid.from_bytes
sort_ids = pyxid.sort_ids
to_sql_value = pyxid.to_sql_value
from_sql_value = pyxid.from_sql_value
id_object_hook = pyxid.id_object_hook
ENCODED_LEN = pyxid.ENCODED_LEN
RAW_LEN = pyxid.RAW_LEN
ErrInvalidID = pyxid.ErrInvalidID
IDJSONEncoder = pyxid.IDJSONEncoder
HAS_SQLALCHEMY = pyxid.HAS_SQLALCHEMY
SQLAlchemyXID = pyxid.SQLAlchemyXID


def _refresh_exports(module: Any) -> None:
    global ID, NilID, new, new_with_time, from_string, from_bytes
    global sort_ids, to_sql_value, from_sql_value, id_object_hook
    global ENCODED_LEN, RAW_LEN, ErrInvalidID, IDJSONEncoder, HAS_SQLALCHEMY, SQLAlchemyXID

    ID = module.ID
    NilID = module.NilID
    new = module.new
    new_with_time = module.new_with_time
    from_string = module.from_string
    from_bytes = module.from_bytes
    sort_ids = module.sort_ids
    to_sql_value = module.to_sql_value
    from_sql_value = module.from_sql_value
    id_object_hook = module.id_object_hook
    ENCODED_LEN = module.ENCODED_LEN
    RAW_LEN = module.RAW_LEN
    ErrInvalidID = module.ErrInvalidID
    IDJSONEncoder = module.IDJSONEncoder
    HAS_SQLALCHEMY = module.HAS_SQLALCHEMY
    SQLAlchemyXID = module.SQLAlchemyXID


_refresh_exports(pyxid)

try:
    from hypothesis import given, strategies as st
    HAS_HYPOTHESIS = True
except ImportError:  # pragma: no cover - optional dependency
    HAS_HYPOTHESIS = False
    def given(*args, **kwargs):  # type: ignore
        def decorator(fn):
            return fn
        return decorator

class _StubStrategies:
        def binary(self, *args, **kwargs):  # type: ignore
            return object()

        def integers(self, *args, **kwargs):  # type: ignore
            return object()

st = _StubStrategies()  # type: ignore


def _generate_ids_multiprocess(count: int) -> Tuple[List[str], bytes]:
    import pyxid

    identifiers = [pyxid.new() for _ in range(count)]
    return [str(identifier) for identifier in identifiers], identifiers[0].machine()

class TestXID(unittest.TestCase):
    def setUp(self) -> None:
        random.seed(0)

    def test_id_parts_extraction(self) -> None:
        cases = [
            (
                ID(bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])),
                1300816219,
                bytes([0x60, 0xF4, 0x86]),
                0xE428,
                4271561,
            ),
            (
                NilID(),
                0,
                bytes([0x00, 0x00, 0x00]),
                0x0000,
                0,
            ),
            (
                ID(bytes([0x00, 0x00, 0x00, 0x00, 0xAA, 0xBB, 0xCC, 0xDD, 0xEE, 0x00, 0x00, 0x01])),
                0,
                bytes([0xAA, 0xBB, 0xCC]),
                0xDDEE,
                1,
            ),
        ]
        for idx, (identifier, timestamp, machine, pid, counter) in enumerate(cases):
            with self.subTest(idx=idx):
                self.assertEqual(
                    identifier.time(), datetime.fromtimestamp(timestamp, tz=timezone.utc)
                )
                self.assertEqual(identifier.machine(), machine)
                self.assertEqual(identifier.pid(), pid)
                self.assertEqual(identifier.counter(), counter)

    def test_padding(self) -> None:
        prefix = bytearray(b"c6e52g2mrqcjl")
        for _ in range(1000):
            encoded = bytearray(ENCODED_LEN)
            encoded[: len(prefix)] = prefix
            encoded[19] = pyxid.ENCODING[0]
            for position in range(13, 19):
                encoded[position] = pyxid.ENCODING[random.randrange(32)]
            value = encoded.decode("ascii")
            identifier = from_string(value)
            self.assertEqual(str(identifier), value)

    def test_new_progression(self) -> None:
        ids = [new() for _ in range(10)]
        for idx in range(1, len(ids)):
            previous = ids[idx - 1]
            current = ids[idx]
            self.assertNotEqual(previous, current)
            diff_seconds = (current.time() - previous.time()).total_seconds()
            self.assertGreaterEqual(diff_seconds, 0)
            self.assertLessEqual(diff_seconds, 30)
            self.assertEqual(previous.machine(), current.machine())
            self.assertEqual(previous.pid(), current.pid())
            self.assertEqual(current.counter() - previous.counter(), 1)

    def test_id_string(self) -> None:
        identifier = ID(
            bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])
        )
        self.assertEqual(str(identifier), "9m4e2mr0ui3e8a215n4g")

    def test_id_encode(self) -> None:
        identifier = ID(
            bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])
        )
        buffer = bytearray(ENCODED_LEN)
        identifier.encode(buffer)
        self.assertEqual(buffer.decode("ascii"), "9m4e2mr0ui3e8a215n4g")

    def test_from_string(self) -> None:
        identifier = from_string("9m4e2mr0ui3e8a215n4g")
        expected = ID(
            bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])
        )
        self.assertEqual(identifier, expected)

    def test_from_string_uppercase(self) -> None:
        value = "9m4e2mr0ui3e8a215n4g"
        expected = ID(
            bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])
        )
        self.assertEqual(from_string(value.upper()), expected)

    def test_from_string_invalid(self) -> None:
        with self.assertRaises(ErrInvalidID):
            from_string("invalid")
        with self.assertRaises(ErrInvalidID):
            from_string("c6e52g2mrqcjl44hf179")

    def test_nil(self) -> None:
        self.assertTrue(NilID().is_nil())
        self.assertFalse(new().is_nil())

    def test_json_value(self) -> None:
        identifier = from_string("9m4e2mr0ui3e8a215n4g")
        self.assertEqual(identifier.to_json_value(), "9m4e2mr0ui3e8a215n4g")
        self.assertIsNone(NilID().to_json_value())

    def test_json_default_helper(self) -> None:
        identifier = new()
        payload = {"id": identifier, "nil": NilID()}
        rendered = json.dumps(payload, default=pyxid.json_default)
        decoded = json.loads(rendered)
        self.assertEqual(decoded["id"], str(identifier))
        self.assertIsNone(decoded["nil"])
        with self.assertRaises(TypeError):
            pyxid.json_default(object())

    def test_time_seconds_helper(self) -> None:
        aware = datetime(2020, 1, 1, 12, 0, tzinfo=timezone.utc)
        naive = datetime(2020, 1, 1, 12, 0)
        self.assertEqual(pyxid._time_seconds(aware), int(aware.timestamp()))
        self.assertEqual(pyxid._time_seconds(naive), int(aware.replace(tzinfo=timezone.utc).timestamp()))
        with self.assertRaises(TypeError):
            pyxid._time_seconds("not-a-time")  # type: ignore[arg-type]

    def test_new_with_time_uses_helper(self) -> None:
        naive = datetime(2020, 6, 15, 8, 30)
        identifier = new_with_time(naive)
        expected = naive.replace(tzinfo=timezone.utc)
        self.assertEqual(identifier.time(), expected)
        cls_identifier = ID.new_with_time(naive)
        self.assertEqual(cls_identifier.time(), expected)

    def test_encode_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            pyxid._encode(b"\x01\x02")  # too short
        destination = bytearray(ENCODED_LEN - 1)
        with self.assertRaises(ValueError):
            pyxid._encode(NilID().bytes(), destination)

    def test_decode_invalid_inputs(self) -> None:
        # Non-ASCII input should trigger ErrInvalidID
        with self.assertRaises(ErrInvalidID):
            pyxid._decode("é" * ENCODED_LEN)
        # Character outside the encoding alphabet is rejected
        bad = "9m4e2mr0ui3e8a215n4!"  # bang is not part of the alphabet
        with self.assertRaises(ErrInvalidID):
            pyxid._decode(bad)

    def test_decode_accepts_bytes(self) -> None:
        identifier = new()
        encoded = identifier.encode()
        self.assertEqual(pyxid._decode(encoded), identifier.bytes())

    @unittest.skipUnless(HAS_HYPOTHESIS, "Hypothesis not installed")
    @given(st.binary(min_size=12, max_size=12))
    def test_binary_roundtrip_hypothesis(self, raw: bytes) -> None:
        identifier = ID(raw)
        encoded = str(identifier)
        decoded = from_string(encoded)
        self.assertEqual(decoded, identifier)
        self.assertEqual(decoded.bytes(), raw)

    @unittest.skipUnless(HAS_HYPOTHESIS, "Hypothesis not installed")
    @given(st.integers(min_value=0, max_value=2**32 - 1))
    def test_timestamp_roundtrip_hypothesis(self, value: int) -> None:
        identifier = new_with_time(value)
        self.assertEqual(int(identifier.time().timestamp()), value)

    def test_id_constructor_and_comparisons(self) -> None:
        base = new()
        duplicate = ID(base)
        self.assertEqual(base, duplicate)
        self.assertEqual(len(base), pyxid.RAW_LEN)
        self.assertTrue(bool(base))
        self.assertFalse(bool(NilID()))
        with self.assertRaises(TypeError):
            ID(123)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ID(b"\x00")
        self.assertEqual(base.compare(base.bytes()), 0)
        with self.assertRaises(ValueError):
            base.compare(b"\x01\x02")
        with self.assertRaises(TypeError):
            base.compare(object())  # type: ignore[arg-type]
        self.assertIs(ID.__eq__(base, 123), NotImplemented)

    def test_pickle_roundtrip(self) -> None:
        identifier = new()
        payload = pickle.dumps(identifier)
        restored = pickle.loads(payload)
        self.assertEqual(restored, identifier)
        self.assertIsInstance(restored, ID)

    def test_copy_helpers(self) -> None:
        identifier = new()
        shallow = copy.copy(identifier)
        deep = copy.deepcopy(identifier)
        self.assertEqual(shallow, identifier)
        self.assertEqual(deep, identifier)
        self.assertIsNot(shallow, identifier)
        self.assertIsNot(deep, identifier)

    def test_id_from_bytes_invalid_length(self) -> None:
        with self.assertRaises(ErrInvalidID):
            ID.from_bytes(b"\x00")

    def test_id_repr_and_hash(self) -> None:
        identifier = new()
        representation = repr(identifier)
        self.assertIn(str(identifier), representation)
        self.assertIsInstance(hash(identifier), int)

    def test_id_equality_notimplemented_on_bad_bytes(self) -> None:
        identifier = new()
        self.assertIs(ID.__eq__(identifier, b"\x00"), NotImplemented)

    def test_id_lt_notimplemented_for_invalid_type(self) -> None:
        identifier = new()
        self.assertIs(ID.__lt__(identifier, object()), NotImplemented)  # type: ignore[arg-type]

    def test_id_full_comparisons(self) -> None:
        ids = [new_with_time(1), new_with_time(2), new_with_time(3)]
        a, b, c = ids
        self.assertTrue(a < b)
        self.assertTrue(b > a)
        self.assertTrue(b >= a)
        self.assertTrue(b <= c)
        self.assertTrue(a != b)
        self.assertFalse(a != a)
        self.assertTrue(b >= b)
        self.assertTrue(b <= b)

    def test_id_comparisons_notimplemented(self) -> None:
        identifier = new()
        self.assertIs(ID.__le__(identifier, object()), NotImplemented)  # type: ignore[arg-type]
        self.assertIs(ID.__gt__(identifier, object()), NotImplemented)  # type: ignore[arg-type]
        self.assertIs(ID.__ge__(identifier, object()), NotImplemented)  # type: ignore[arg-type]
        self.assertIs(ID.__ne__(identifier, object()), NotImplemented)  # type: ignore[arg-type]

    def test_id_comparison_with_bytes_protocol(self) -> None:
        identifier = new()

        class Adapter:
            def __init__(self, payload: bytes) -> None:
                self.payload = payload

            def __bytes__(self) -> bytes:
                return self.payload

        same = Adapter(identifier.bytes())
        other = Adapter(new().bytes())
        self.assertTrue(identifier == same)
        self.assertFalse(identifier == other)
        self.assertTrue(identifier < Adapter(bytes([0xFF]) * RAW_LEN))
        bad = Adapter(b"short")
        with self.assertRaises(ValueError):
            identifier.compare(bad)

    def test_id_is_zero_alias(self) -> None:
        self.assertTrue(NilID().is_zero())
        self.assertFalse(new().is_zero())

    def test_id_format_helpers(self) -> None:
        identifier = new()
        string_form = str(identifier)
        self.assertEqual(format(identifier, ""), string_form)
        self.assertEqual(format(identifier, ">24"), format(string_form, ">24"))
        self.assertEqual(format(identifier, "upper"), string_form.upper())
        self.assertEqual(format(identifier, "upper>24"), format(string_form.upper(), ">24"))
        self.assertEqual(format(identifier, "lower"), string_form.lower())
        self.assertEqual(format(identifier, "u>24"), format(string_form.upper(), ">24"))
        self.assertEqual(format(identifier, "raw"), identifier.bytes().hex())
        self.assertEqual(format(identifier, "RAW"), identifier.bytes().hex().upper())
        self.assertEqual(format(identifier, "raw^24"), format(identifier.bytes().hex(), "^24"))
        self.assertEqual(format(identifier, "s^24"), format(string_form, "^24"))
        with self.assertRaises(ValueError):
            format(identifier, "unknown")
        # Explicit width helpers
        self.assertEqual(identifier.pid(), int.from_bytes(identifier.pid_bytes(), "big"))
        self.assertEqual(identifier.counter(), int.from_bytes(identifier.counter_bytes(), "big"))
        self.assertEqual(len(identifier.pid_bytes()), 2)
        self.assertEqual(len(identifier.counter_bytes()), 3)

    def test_counter_wraps_at_24_bits(self) -> None:
        module = importlib.reload(pyxid)
        _refresh_exports(module)
        with mock.patch("pyxid._COUNTER", 0xFFFFFF - 1), mock.patch("pyxid._COUNTER_LOCK"):
            first = module._next_counter()
            second = module._next_counter()
            self.assertEqual(first, 0xFFFFFF)
            self.assertEqual(second, 0x000000)
        module = importlib.reload(pyxid)
        _refresh_exports(module)

    def test_concurrent_uniqueness(self) -> None:
        ids: List[ID] = []
        lock = threading.Lock()

        def produce(count: int) -> None:
            local = [new() for _ in range(count)]
            with lock:
                ids.extend(local)

        threads = [threading.Thread(target=produce, args=(250,)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(ids), 8 * 250)
        self.assertEqual(len({str(identifier) for identifier in ids}), len(ids))

    def test_multiprocess_uniqueness(self) -> None:
        counts = [128] * 4
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(len(counts)) as pool:
            results = pool.map(_generate_ids_multiprocess, counts)

        all_ids: List[str] = []
        for batch, machine in results:
            self.assertEqual(len(machine), 3)
            all_ids.extend(batch)

        total = sum(counts)
        self.assertEqual(len(all_ids), total)
        self.assertEqual(len(set(all_ids)), total)

    def test_far_future_timestamp(self) -> None:
        future = datetime(2100, 1, 1, tzinfo=timezone.utc)
        identifier = new_with_time(future)
        self.assertEqual(identifier.time().year, 2100)

    def test_sql_value_helpers(self) -> None:
        identifier = new()
        string_value = str(identifier)
        raw_bytes = identifier.bytes()

        self.assertEqual(to_sql_value(identifier), string_value)
        self.assertEqual(to_sql_value(string_value), string_value)
        self.assertEqual(to_sql_value(raw_bytes), string_value)
        nil_identifier = NilID()
        nil_string = str(nil_identifier)
        nil_bytes = nil_identifier.bytes()
        self.assertIsNone(to_sql_value(nil_identifier))
        self.assertIsNone(to_sql_value(nil_string))
        self.assertIsNone(to_sql_value(nil_bytes))
        self.assertIsNone(to_sql_value(None))
        with self.assertRaises(TypeError):
            to_sql_value(123)  # type: ignore[arg-type]
        with self.assertRaises(ErrInvalidID):
            to_sql_value("invalid")

        self.assertEqual(from_sql_value(identifier), identifier)
        self.assertEqual(from_sql_value(string_value), identifier)
        self.assertEqual(from_sql_value(raw_bytes), identifier)
        self.assertEqual(from_sql_value(memoryview(raw_bytes)), identifier)
        self.assertIsNone(from_sql_value(None))
        with self.assertRaises(TypeError):
            from_sql_value(123)  # type: ignore[arg-type]
        with self.assertRaises(ErrInvalidID):
            from_sql_value("invalid")

    def test_scan_classmethod(self) -> None:
        identifier = new()
        self.assertEqual(ID.scan(str(identifier)), identifier)
        self.assertTrue(ID.scan(None).is_nil())
        with self.assertRaises(TypeError):
            ID.scan(object())  # type: ignore[arg-type]

    @unittest.skipUnless(HAS_SQLALCHEMY, "SQLAlchemy not installed")
    def test_sqlalchemy_type_roundtrip(self) -> None:
        if not HAS_SQLALCHEMY:
            self.skipTest("SQLAlchemy not installed")
        from sqlalchemy import Column, Integer, create_engine
        from sqlalchemy.orm import Session, declarative_base

        Base = declarative_base()

        class Record(Base):
            __tablename__ = "xid_records"
            pk = Column(Integer, primary_key=True)
            value = Column(SQLAlchemyXID(), nullable=True)

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)

        identifier = new()
        with Session(engine) as session:
            session.add_all([Record(value=identifier), Record(value=None)])
            session.commit()
            rows = session.query(Record).order_by(Record.pk).all()

        engine.dispose()

        self.assertEqual(len(rows), 2)
        self.assertIsInstance(rows[0].value, ID)
        self.assertEqual(rows[0].value, identifier)
        self.assertIsNone(rows[1].value)

    @unittest.skipUnless(HAS_SQLALCHEMY, "SQLAlchemy not installed")
    def test_sqlalchemy_type_fallback_reload(self) -> None:
        with mock.patch.dict(sys.modules, {"sqlalchemy": None, "sqlalchemy.types": None}):
            module = importlib.reload(pyxid)
            try:
                self.assertFalse(module.HAS_SQLALCHEMY)
                with self.assertRaises(ImportError):
                    module.SQLAlchemyXID()
            finally:
                module = importlib.reload(pyxid)
                _refresh_exports(module)

    @unittest.skipIf(HAS_SQLALCHEMY, "SQLAlchemy installed")
    def test_sqlalchemy_type_requires_dependency(self) -> None:
        with self.assertRaises(ImportError):
            SQLAlchemyXID()

    def test_sqlalchemy_type_with_fake_types(self) -> None:
        fake_types = SimpleNamespace()

        class FakeTypeDecorator:
            cache_ok = True

            def __init__(self, *args, **kwargs) -> None:
                pass

        class FakeString:
            def __init__(self, length: int) -> None:
                self.length = length

        fake_types.TypeDecorator = FakeTypeDecorator
        fake_types.String = FakeString
        fake_sqlalchemy = SimpleNamespace(types=fake_types)

        with mock.patch.dict(sys.modules, {"sqlalchemy": fake_sqlalchemy, "sqlalchemy.types": fake_types}):
            module = importlib.reload(pyxid)
            try:
                _refresh_exports(module)
                self.assertTrue(module.HAS_SQLALCHEMY)
                type_instance = module.SQLAlchemyXID()
                identifier = module.new()
                self.assertEqual(type_instance.process_bind_param(identifier, None), str(identifier))
                self.assertEqual(type_instance.process_result_value(str(identifier), None), identifier)
            finally:
                module = importlib.reload(pyxid)
                _refresh_exports(module)

    def test_sqlite_dbapi_roundtrip(self) -> None:
        import sqlite3

        pyxid.register_sqlite()
        connection = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES)
        try:
            connection.execute("CREATE TABLE records (value XID)")
            identifier = new()
            connection.execute("INSERT INTO records (value) VALUES (?)", (identifier,))
            connection.execute("INSERT INTO records (value) VALUES (?)", (NilID(),))
            connection.commit()
            rows = connection.execute("SELECT value FROM records ORDER BY rowid").fetchall()
        finally:
            connection.close()

        self.assertEqual(rows[0][0], identifier)
        self.assertIsNone(rows[1][0])

    def test_json_helpers(self) -> None:
        identifier = new()
        self.assertEqual(identifier.__json__(), str(identifier))
        restored = ID.from_json_value(str(identifier))
        self.assertEqual(restored, identifier)
        self.assertIsInstance(restored, ID)
        self.assertEqual(ID.from_json_value(None), NilID())

    def test_json_encoder_integration(self) -> None:
        identifier = new()
        payload = {"id": identifier, "nil": NilID(), "other": "value"}
        rendered = json.dumps(payload, cls=IDJSONEncoder)
        decoded = json.loads(rendered)
        self.assertEqual(decoded["id"], str(identifier))
        self.assertIsNone(decoded["nil"])
        self.assertEqual(decoded["other"], "value")

    def test_json_encoder_fallback(self) -> None:
        class Custom:
            pass

        with self.assertRaises(TypeError):
            json.dumps(Custom(), cls=IDJSONEncoder)

    def test_marshal_text_roundtrip(self) -> None:
        identifier = new()
        text = identifier.marshal_text()
        rebuilt = ID.from_text(text)
        self.assertEqual(rebuilt, identifier)

        target = NilID()
        target.__unmarshal_text__(text)
        self.assertEqual(target, identifier)

    def test_id_object_hook_default_keys(self) -> None:
        identifier = new()
        payload = {"id": identifier, "nested": {"ID": identifier}}
        rendered = json.dumps(payload, cls=IDJSONEncoder)
        result = json.loads(rendered, object_hook=id_object_hook())
        self.assertIsInstance(result["id"], ID)
        self.assertEqual(result["id"], identifier)
        self.assertIsInstance(result["nested"]["ID"], ID)
        self.assertEqual(result["nested"]["ID"], identifier)

    def test_id_object_hook_with_custom_keys(self) -> None:
        identifier = new()
        payload = {"custom": identifier, "id": str(identifier)}
        rendered = json.dumps(payload, cls=IDJSONEncoder)
        result = json.loads(rendered, object_hook=id_object_hook({"custom"}))
        self.assertEqual(result["custom"], identifier)
        self.assertIsInstance(result["id"], str)

    def test_id_object_hook_handles_nil(self) -> None:
        payload = {"id": NilID(), "other": "noop"}
        rendered = json.dumps(payload, cls=IDJSONEncoder)
        result = json.loads(rendered, object_hook=id_object_hook())
        self.assertTrue(result["id"].is_nil())
        self.assertEqual(result["other"], "noop")

    def test_id_object_hook_ignores_invalid(self) -> None:
        payload = {"id": "not-an-id"}
        rendered = json.dumps(payload)
        result = json.loads(rendered, object_hook=id_object_hook())
        self.assertEqual(result["id"], "not-an-id")

    def test_from_bytes(self) -> None:
        raw = bytes([0x4D, 0x88, 0xE1, 0x5B, 0x60, 0xF4, 0x86, 0xE4, 0x28, 0x41, 0x2D, 0xC9])
        identifier = from_bytes(raw)
        self.assertEqual(bytes(identifier), raw)
        with self.assertRaises(ErrInvalidID):
            from_bytes(raw + b"\x00")

    def test_sort(self) -> None:
        ids = [new_with_time(1), new_with_time(2), new_with_time(0)]
        random.shuffle(ids)
        sort_ids(ids)
        self.assertEqual([id_.time().timestamp() for id_ in ids], [0, 1, 2])

    def test_class_constructors(self) -> None:
        instance = ID.new()
        self.assertIsInstance(instance, ID)
        restored = ID.from_string(str(instance))
        self.assertEqual(instance, restored)
        raw = instance.bytes()
        self.assertEqual(ID.from_bytes(raw), instance)

    def test_from_string_random_mutations(self) -> None:
        base = new()
        base_string = str(base)
        for index in range(len(base_string)):
            for char in string.ascii_letters + string.digits:
                if char == base_string[index]:
                    continue
                mutated = base_string[:index] + char + base_string[index + 1 :]
                try:
                    candidate = from_string(mutated)
                except ErrInvalidID:
                    continue
                if char.lower() == base_string[index]:
                    self.assertEqual(candidate, base)
                    continue
                self.assertNotEqual(candidate, base)

    def test_machine_id_from_env(self) -> None:
        original = os.getenv("XID_MACHINE_ID")
        try:
            os.environ["XID_MACHINE_ID"] = "123"
            result = pyxid._read_machine_id_from_env()
            self.assertEqual(result, bytes([0, 0, 123]))
            os.environ["XID_MACHINE_ID"] = "16777214"
            result = pyxid._read_machine_id_from_env()
            self.assertEqual(result, bytes([0xFF, 0xFF, 0xFE]))
            os.environ["XID_MACHINE_ID"] = "-1"
            with self.assertRaises(RuntimeError):
                pyxid._read_machine_id_from_env()
            os.environ["XID_MACHINE_ID"] = "xyz"
            with self.assertRaises(RuntimeError):
                pyxid._read_machine_id_from_env()
        finally:
            if original is None:
                os.environ.pop("XID_MACHINE_ID", None)
            else:
                os.environ["XID_MACHINE_ID"] = original

    def test_read_platform_machine_id_linux(self) -> None:
        def fake_read_text(self: pyxid.Path, encoding: str = "ascii") -> str:
            if str(self) == "/etc/machine-id":
                return "linux-id"
            raise FileNotFoundError

        with mock.patch("pyxid.sys.platform", "linux"), mock.patch(
            "pyxid.Path.read_text", new=fake_read_text
        ):
            self.assertEqual(pyxid._read_platform_machine_id(), "linux-id")

    def test_read_platform_machine_id_linux_fallback(self) -> None:
        calls: list[str] = []

        def fake_read_text(self: pyxid.Path, encoding: str = "ascii") -> str:
            calls.append(str(self))
            if str(self) == "/sys/class/dmi/id/product_uuid":
                return "fallback-id"
            raise FileNotFoundError

        with mock.patch("pyxid.sys.platform", "linux"), mock.patch(
            "pyxid.Path.read_text", new=fake_read_text
        ):
            self.assertEqual(pyxid._read_platform_machine_id(), "fallback-id")
        self.assertEqual(calls.count("/etc/machine-id"), 1)
        self.assertEqual(calls.count("/sys/class/dmi/id/product_uuid"), 1)

    def test_read_platform_machine_id_darwin(self) -> None:
        with mock.patch("pyxid.sys.platform", "darwin"), mock.patch(
            "pyxid.shutil.which", return_value=None
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())

        darwin_output = '    "IOPlatformUUID" = "ABC-123"\n'
        process = SimpleNamespace(returncode=0, stdout=darwin_output)
        with mock.patch("pyxid.sys.platform", "darwin"), mock.patch(
            "pyxid.shutil.which", return_value="/usr/sbin/ioreg"
        ), mock.patch("pyxid.subprocess.run", return_value=process):
            self.assertEqual(pyxid._read_platform_machine_id(), "abc-123")

    def test_read_platform_machine_id_darwin_failures(self) -> None:
        bad_process = SimpleNamespace(returncode=1, stdout="")
        with mock.patch("pyxid.sys.platform", "darwin"), mock.patch(
            "pyxid.shutil.which", return_value="/usr/sbin/ioreg"
        ), mock.patch("pyxid.subprocess.run", return_value=bad_process):
            self.assertIsNone(pyxid._read_platform_machine_id())

        malformed = '    "IOPlatformUUID" - "nope"\n'
        process = SimpleNamespace(returncode=0, stdout=malformed)
        with mock.patch("pyxid.sys.platform", "darwin"), mock.patch(
            "pyxid.shutil.which", return_value="/usr/sbin/ioreg"
        ), mock.patch("pyxid.subprocess.run", return_value=process):
            self.assertIsNone(pyxid._read_platform_machine_id())

    def test_read_platform_machine_id_windows(self) -> None:
        fake_module = SimpleNamespace()
        fake_module.HKEY_LOCAL_MACHINE = object()
        fake_module.KEY_READ = 0x1
        fake_module.KEY_WOW64_64KEY = 0x2
        fake_module.OpenKey = mock.Mock(return_value="key")
        fake_module.QueryValueEx = mock.Mock(return_value=("FAKE-GUID", None))
        fake_module.CloseKey = mock.Mock()
        with mock.patch("pyxid.sys.platform", "win32"), mock.patch.dict(
            "sys.modules", {"winreg": fake_module}
        ):
            self.assertEqual(pyxid._read_platform_machine_id(), "FAKE-GUID")
            fake_module.OpenKey.assert_called_once()
            fake_module.CloseKey.assert_called_once_with("key")

    def test_read_platform_machine_id_windows_import_error(self) -> None:
        with mock.patch("pyxid.sys.platform", "win32"):
            sys.modules.pop("winreg", None)
            self.assertIsNone(pyxid._read_platform_machine_id())

    def test_read_platform_machine_id_windows_openkey_error(self) -> None:
        fake_module = SimpleNamespace()
        fake_module.HKEY_LOCAL_MACHINE = object()
        fake_module.KEY_READ = 0x1
        fake_module.KEY_WOW64_64KEY = 0x2
        fake_module.OpenKey = mock.Mock(side_effect=OSError("boom"))
        fake_module.CloseKey = mock.Mock()
        with mock.patch("pyxid.sys.platform", "win32"), mock.patch.dict(
            "sys.modules", {"winreg": fake_module}
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())
        fake_module.OpenKey.assert_called_once()

    def test_read_platform_machine_id_windows_empty_guid(self) -> None:
        fake_module = SimpleNamespace()
        fake_module.HKEY_LOCAL_MACHINE = object()
        fake_module.KEY_READ = 0x1
        fake_module.KEY_WOW64_64KEY = 0x2
        fake_module.OpenKey = mock.Mock(return_value="key")
        fake_module.QueryValueEx = mock.Mock(return_value=("   ", None))
        fake_module.CloseKey = mock.Mock()
        with mock.patch("pyxid.sys.platform", "win32"), mock.patch.dict(
            "sys.modules", {"winreg": fake_module}
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())
        fake_module.CloseKey.assert_called_once_with("key")

    def test_read_platform_machine_id_freebsd(self) -> None:
        process = SimpleNamespace(returncode=0, stdout="freebsd-id\n")
        with mock.patch("pyxid.sys.platform", "freebsd13"), mock.patch(
            "pyxid.subprocess.run", return_value=process
        ):
            self.assertEqual(pyxid._read_platform_machine_id(), "freebsd-id")

    def test_read_platform_machine_id_freebsd_failure(self) -> None:
        process = SimpleNamespace(returncode=1, stdout="freebsd-id\n")
        with mock.patch("pyxid.sys.platform", "freebsd13"), mock.patch(
            "pyxid.subprocess.run", return_value=process
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())

    def test_read_platform_machine_id_openbsd(self) -> None:
        process = SimpleNamespace(returncode=0, stdout="openbsd-id\n")
        with mock.patch("pyxid.sys.platform", "openbsd7"), mock.patch(
            "pyxid.subprocess.run", return_value=process
        ):
            self.assertEqual(pyxid._read_platform_machine_id(), "openbsd-id")

    def test_read_platform_machine_id_openbsd_failure(self) -> None:
        process = SimpleNamespace(returncode=0, stdout="   \n")
        with mock.patch("pyxid.sys.platform", "openbsd7"), mock.patch(
            "pyxid.subprocess.run", return_value=process
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())

    def test_read_platform_machine_id_oserror(self) -> None:
        with mock.patch("pyxid.sys.platform", "darwin"), mock.patch(
            "pyxid.shutil.which", side_effect=OSError("boom")
        ):
            self.assertIsNone(pyxid._read_platform_machine_id())

    def test_machine_id_lazy_initialisation(self) -> None:
        module = importlib.reload(pyxid)
        _refresh_exports(module)
        try:
            self.assertIsNone(module._MACHINE_ID)
            with mock.patch.object(
                module, "_read_machine_id", wraps=module._read_machine_id
            ) as spy:
                first = module.new()
                self.assertTrue(spy.called)
                self.assertIsNotNone(module._MACHINE_ID)
                module.new()
                self.assertEqual(spy.call_count, 1)
                self.assertEqual(first.machine(), module.new().machine())
        finally:
            module = importlib.reload(pyxid)
            _refresh_exports(module)

    def test_read_machine_id_paths(self) -> None:
        with mock.patch.dict(os.environ, {"XID_MACHINE_ID": "42"}):
            self.assertEqual(pyxid._read_machine_id(), bytes([0x00, 0x00, 0x2A]))

        with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
            "pyxid._read_platform_machine_id", return_value="abc"
        ):
            self.assertEqual(pyxid._read_machine_id(), hashlib.sha256(b"abc").digest()[:3])

        with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
            "pyxid._read_platform_machine_id", return_value=None
        ), mock.patch("pyxid.socket.gethostname", return_value="pyxid-host"):
            expected = hashlib.sha256(b"pyxid-host").digest()[:3]
            self.assertEqual(pyxid._read_machine_id(), expected)

        with mock.patch.dict(os.environ, {}, clear=True), mock.patch(
            "pyxid._read_platform_machine_id", return_value=None
        ), mock.patch("pyxid.socket.gethostname", side_effect=OSError("boom")), mock.patch(
            "pyxid.os.urandom", return_value=b"\x01\x02\x03"
        ):
            self.assertEqual(pyxid._read_machine_id(), b"\x01\x02\x03")

    def test_cpuset_pid_hashing(self) -> None:
        with mock.patch("pathlib.Path.read_bytes", return_value=b"/sandbox\n"), mock.patch(
            "os.getpid", return_value=1234
        ):
            module = importlib.reload(pyxid)
            _refresh_exports(module)
        try:
            expected = 1234 ^ module.binascii.crc32(b"/sandbox\n")
            self.assertEqual(module._PID, expected)
        finally:
            module = importlib.reload(pyxid)
            _refresh_exports(module)



if __name__ == "__main__":
    unittest.main()
