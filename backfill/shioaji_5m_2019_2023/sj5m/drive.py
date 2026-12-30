"""最小的 Google Drive 用戶端（只用標準函式庫）。權限範圍 drive.file：只看得到本程式自己建立的檔案。

錯誤訊息只保留狀態碼與 Google 回的錯誤代號，不含網址、權杖、密鑰。
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"


class DriveError(Exception):
    pass


class DriveStore:
    def __init__(self, client_id, client_secret, refresh_token, opener=urllib.request.urlopen, sleep=time.sleep):
        self._cred = {"client_id": client_id, "client_secret": client_secret,
                      "refresh_token": refresh_token, "grant_type": "refresh_token"}
        self.opener, self.sleep = opener, sleep
        self._token, self._expires = None, 0

    def _send(self, req):
        for attempt in range(1, 7):
            try:
                with self.opener(req, timeout=120) as r:
                    return r.read()
            except urllib.error.HTTPError as ex:
                code, reason = ex.code, ""
                try:
                    err = json.loads(ex.read() or b"{}").get("error")
                    reason = err if isinstance(err, str) else (err or {}).get("errors", [{}])[0].get("reason", "")
                except Exception:  # noqa: BLE001
                    pass
                retry = code == 429 or code >= 500 or (code == 403 and "ateLimit" in reason)
                if not retry or attempt == 6:
                    raise DriveError(f"HTTP {code} {reason}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == 6:
                    raise DriveError("network") from None
            self.sleep(2 ** attempt)

    def _auth(self):
        if time.time() > self._expires - 120:
            body = urllib.parse.urlencode(self._cred).encode()
            j = json.loads(self._send(urllib.request.Request(TOKEN_URL, data=body)))
            self._token, self._expires = j["access_token"], time.time() + j.get("expires_in", 3600)
        return {"Authorization": f"Bearer {self._token}"}

    def _call(self, url, method="GET", data=None, content_type=None):
        headers = self._auth()
        if content_type:
            headers["Content-Type"] = content_type
        return self._send(urllib.request.Request(url, data=data, headers=headers, method=method))

    def _query(self, q):
        out, page = [], None
        while True:
            params = {"q": q, "fields": "nextPageToken,files(id,name)", "pageSize": 1000}
            if page:
                params["pageToken"] = page
            j = json.loads(self._call(f"{API}?{urllib.parse.urlencode(params)}"))
            out += j.get("files", [])
            page = j.get("nextPageToken")
            if not page:
                return out

    def find_folder(self, name):
        """不限定上層：使用者把資料夾拖到別處後仍找得到。"""
        found = self._query(f"name = '{name}' and mimeType = '{FOLDER}' and trashed = false")
        return found[0]["id"] if found else None

    def list(self, parent):
        return {f["name"]: f["id"] for f in self._query(f"'{parent}' in parents and trashed = false")}

    def mkdir(self, parent, name):
        meta = {"name": name, "mimeType": FOLDER, **({"parents": [parent]} if parent else {})}
        return json.loads(self._call(API, "POST", json.dumps(meta).encode(), "application/json"))["id"]

    def download(self, file_id):
        return self._call(f"{API}/{file_id}?alt=media")

    def create(self, parent, name, data):
        mark = uuid.uuid4().hex
        meta = json.dumps({"name": name, "parents": [parent]})
        body = (f"--{mark}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{mark}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{mark}--".encode()
        return json.loads(self._call(f"{UPLOAD}?uploadType=multipart", "POST", body,
                                     f"multipart/related; boundary={mark}"))["id"]

    def update(self, file_id, data):
        self._call(f"{UPLOAD}/{file_id}?uploadType=media", "PATCH", data, "application/octet-stream")
