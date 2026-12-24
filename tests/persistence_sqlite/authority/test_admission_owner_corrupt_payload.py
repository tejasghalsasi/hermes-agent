"""A corrupt session_admissions.payload_json row is skipped, not a JSONDecodeError (#175638)."""

from persistence.sqlite.authority import _admission_owner as owner


class _ReadHolder:
    def __init__(self, rows):
        self.rows = rows

    def _read_all(self, query, params):
        return self.rows


class _Cursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        return _Cursor(self.rows.get(params[0]))


class _WriteHolder:
    def __init__(self, rows):
        self.rows = rows

    def _execute_write(self, write):
        return write(_Conn(self.rows))


def test_webhook_ingress_skips_a_corrupt_payload_row():
    rows = [{"payload_json": "{bad"}, {"payload_json": '{"native_text_v1": {"text": "hi"}}'}]
    assert owner.webhook_ingress_payloads(_ReadHolder(rows), "chat-1") == [{"native_text_v1": {"text": "hi"}}]


def test_webhook_ingress_reads_a_valid_payload():
    rows = [{"payload_json": '{"native_text_v1": {"text": "hi"}}'}]
    assert owner.webhook_ingress_payloads(_ReadHolder(rows), "chat-1") == [{"native_text_v1": {"text": "hi"}}]


def test_compact_api_payloads_skips_a_corrupt_row():
    holder = _WriteHolder({"adm-1": ("{bad", "req-1")})
    assert owner.compact_api_payloads(holder, ["adm-1"]) == 0
