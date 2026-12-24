"""Local Codex connection profiles. Only publish explicitly shared model aliases."""
from __future__ import annotations

import base64
import ctypes
from dataclasses import asdict, dataclass, field, replace
import json
import os
import re
from urllib.parse import urlsplit
from uuid import uuid4

EFFORTS = ("auto", "low", "medium", "high", "xhigh")
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")
KEY_ENV = "CONDUCTOR_RELAY_API_KEY"


def _dpapi(data: bytes, binding: str, *, decrypt=False) -> bytes:
    """Use current-user DPAPI, including the destination in the optional entropy."""
    if os.name != "nt":
        raise ValueError("保存 API Key 需要 Windows 当前用户的数据保护服务。")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    def blob(raw):
        return Blob(len(raw), ctypes.cast(ctypes.create_string_buffer(raw), ctypes.c_void_p))

    source, entropy, out = blob(data), blob(binding.encode()), Blob()
    crypt = ctypes.windll.crypt32
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not operation(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(out)):
        raise ValueError("Windows 无法处理此密钥，请用当前用户重新填写。")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.memset(out.data, 0, out.size)
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def validate_url(raw):
    url = raw.strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        valid = (parsed.hostname and not parsed.username and parsed.password is None
                 and parsed.port != 0 and (parsed.scheme == "https" or (parsed.scheme == "http" and local))
                 and re.fullmatch(r"[!-~]{1,1024}", url) and not any(c in url for c in "\\?#@")
                 and not parsed.path.lower().endswith(("/responses", "/chat/completions")))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("请输入 HTTPS Base URL，例如 https://api.example.com/v1。仅本机允许 HTTP，地址中不能含密钥、参数或 /responses。")
    return url


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    provider: str
    model: str
    effort: str
    context: int | None = None
    exposed: bool = False
    url: str = ""
    sealed: str = field(default="", repr=False)
    memory: bool = False

    def key(self):
        if self.provider != "relay" or not self.sealed:
            raise ValueError("缺少 API Key。")
        return _dpapi(base64.b64decode(self.sealed), self.id + "|" + self.url, decrypt=True).decode()

    def public(self):
        return dict(id=self.id, name=self.name, model=self.model)

    def local(self):
        return dict(self.public(), provider=self.provider, effort=self.effort,
                    context=self.context, exposed=self.exposed, url=self.url, has_key=bool(self.sealed),
                    memory=self.memory)

    @classmethod
    def parse(cls, data, old=None):
        uid = old.id if old else uuid4().hex[:16]
        name = data.get("name", "").strip()
        provider = data.get("provider")
        model = data.get("model", "").strip()
        effort = data.get("effort", "auto")
        size = data.get("context", "").strip()
        if not re.fullmatch(r"[\w .()（）+·/-]{1,48}", name):
            raise ValueError("配置名称限 1–48 个字符，可使用中英文、数字、空格和常用连接符。")
        if provider not in ("account", "relay") or (old and old.provider != provider):
            raise ValueError("请选择当前账号或自定义 API。修改渠道类型请新建配置。")
        if (provider == "relay" or model) and not MODEL.fullmatch(model):
            raise ValueError("请输入有效的模型 ID，自定义 API 必须指定模型。")
        if effort not in EFFORTS:
            raise ValueError("请选择有效的推理强度。")
        if size and (not re.fullmatch("[0-9]{1,10}", size) or not 1 <= int(size) <= 2_147_483_647):
            raise ValueError("上下文窗口应填写正整数 token 数，或留空跟随模型。")
        exposed = data.get("exposed", "0") == "1"
        url = sealed = ""
        if provider == "relay":
            url = validate_url(data.get("url", ""))
            key = data.get("key", "").strip()
            if key:
                if not re.fullmatch(r"[!-~]{1,4096}", key):
                    raise ValueError("API Key 格式不正确，请勿包含空格或换行。")
                if len(key) >= 8 and any(key in item for item in (name, model, url)):
                    raise ValueError("请勿将 API Key 填入地址、名称或模型 ID。")
                sealed = base64.b64encode(_dpapi(key.encode(), uid + "|" + url)).decode("ascii")
            elif old and old.url == url and old.sealed:
                sealed = old.sealed
            else:
                raise ValueError("新增自定义 API 或更改地址时需要填写 API Key。")
        if "memory" in data and data["memory"] not in ("0", "1"):
            raise ValueError("请选择是否共享本机 Codex 记忆。")
        # Never carry the previous endpoint's consent across a URL change.
        keep_memory = bool(old and old.memory and old.url == url)
        memory = data["memory"] == "1" if "memory" in data else keep_memory
        return cls(uid, name, provider, model, effort, int(size) if size else None,
                   exposed, url, sealed, memory)


class Catalog:
    """One catalog per local workspace and owner binding. Caller holds the engine lock."""

    def __init__(self, db, scope, online):
        self.db, self.scope, self.online = db, "profiles:" + scope, online
        stored = db.execute("SELECT value FROM preferences WHERE name=?", (self.scope,)).fetchone()
        if stored:
            data = json.loads(stored[0])
            self.profiles = {p["id"]: Profile(**p) for p in data["items"]}
            self.current, self.revision = data["current"], data["revision"]
        else:
            self.current, self.revision = "account", "initial"
            self.profiles = {"account": Profile("account", "当前账号", "account",
                os.getenv("DOT_CODEX_MODEL", "").strip(), os.getenv("DOT_CODEX_EFFORT",
                "medium" if online else "xhigh"), exposed=online)}

    def local(self):
        return dict(current=self.current, revision=self.revision,
                    items=[p.local() for p in self.profiles.values()])

    def shared(self):
        return [dict(p.public(), default=p.id == self.current)
                for p in self.profiles.values() if self.online and p.exposed]

    def pick(self, profile_id="", *, remote=False):
        p = self.profiles.get(profile_id or self.current)
        if not p or (remote and (not self.online or not p.exposed)):
            raise ValueError("此配置不可用。请用 list_codex_profiles 查看已开放的配置并指定 profile_id。")
        return p

    def change(self, data):
        if data.get("revision") != self.revision:
            raise ValueError("配置已变更，请重新打开模型设置。")
        action, uid = data.get("action"), data.get("id", "")
        items, current = self.profiles.copy(), self.current
        old = items.get(uid)
        if not old and (uid or action not in ("save", "test")):
            raise ValueError("找不到此模型配置。")
        if action in ("save", "test"):
            new = Profile.parse(data, old)
            if action == "test":
                return new
            if any(p.id != new.id and p.name.casefold() == new.name.casefold() for p in items.values()):
                raise ValueError("配置名称已存在，请换一个名称。")
            items[new.id] = new if self.online else replace(new, exposed=False)
        elif action == "select":
            current = uid
        elif action == "expose" and self.online and data.get("exposed") in ("0", "1"):
            items[uid] = replace(old, exposed=data["exposed"] == "1")
        elif action == "delete":
            if uid in ("account", current):
                raise ValueError("内置账号和当前默认配置不能删除，请先切换默认配置。")
            del items[uid]
        else:
            raise ValueError("无效的配置操作。")
        revision = uuid4().hex
        record = dict(current=current, revision=revision, items=[asdict(p) for p in items.values()])
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO preferences VALUES (?,?)",
                            (self.scope, json.dumps(record, ensure_ascii=False)))
        self.profiles, self.current, self.revision = items, current, revision
