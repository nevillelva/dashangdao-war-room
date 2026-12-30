import io, json, urllib.error
from sj5m.drive import DriveStore

class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): pass

def make(replies):
    seen = []
    def opener(req, timeout=60):
        seen.append(req)
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return Resp(r if isinstance(r, bytes) else json.dumps(r).encode())
    return DriveStore("cid", "csecret", "rtoken", opener=opener, sleep=lambda s: None), seen

TOKEN = {"access_token": "AT", "expires_in": 3600}

def test_token_from_refresh_token_then_paged_listing():
    s, seen = make([TOKEN, {"files": [{"id": "1", "name": "a"}], "nextPageToken": "n"}, {"files": [{"id": "2", "name": "b"}]}])
    assert s.list("P") == {"a": "1", "b": "2"}
    assert b"grant_type=refresh_token" in seen[0].data and seen[1].headers["Authorization"] == "Bearer AT"

def test_create_is_multipart_and_rate_limit_is_retried():
    err = urllib.error.HTTPError("u", 429, "slow", {}, None)
    s, seen = make([TOKEN, err, {"id": "9"}])
    assert s.create("P", "x.bin", b"\x00\x01") == "9"
    body = seen[-1].data
    assert b'"parents": ["P"]' in body and b"\x00\x01" in body and "multipart/related" in seen[-1].headers["Content-type"]

def test_errors_never_carry_tokens():
    err = urllib.error.HTTPError("https://x?token=rtoken", 400, "bad rtoken", {}, io.BytesIO(b'{"error":"invalid_grant"}'))
    s, _ = make([err])
    try:
        s.list("P")
    except Exception as ex:
        assert "invalid_grant" in str(ex) and "rtoken" not in str(ex) and "csecret" not in str(ex)
    else:
        raise AssertionError("expected error")
