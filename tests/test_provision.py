"""Offline tests for installation, integrity and upgrades."""
import hashlib
import io
import json
from pathlib import Path
import threading
import zipfile
import pytest

from rtsubs.provision import Provision, Cancelled, SetupError, exclusive
from rtsubs.profiles import CATALOG, Plan, active, recommend, ready
from rtsubs import profiles, __version__
from rtsubs.service import server, host, cache

ROOT = Path(__file__).resolve().parents[1]
SHA = lambda b:hashlib.sha256(b).hexdigest()


def item(body=b"kotoba", **extra):
    return dict(group="k2", dest="models/test.gguf", size=len(body),
                sha256=SHA(body), urls=["https://example.invalid/test.gguf"], **extra)


class Reply:
    def __init__(self, data, status=200, offset=None):
        self.status_code = status
        self.url = "https://example.invalid/test.gguf"
        self.headers = {"Content-Length":str(len(data))}
        if offset is not None:
            self.headers["Content-Range"]=f"bytes {offset}-5/6"
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self,_):
        for i in range(0,len(self.data),2):
            yield self.data[i:i+2]


def installer(root, monkeypatch, response=None):
    obj=Provision(root,reuse=False)
    obj.total=6
    monkeypatch.setattr(obj.session, "get", response or
                        (lambda *a,**k: pytest.fail("unexpected network")))
    monkeypatch.setattr(obj.cancel,"wait",lambda seconds:False)
    return obj


def test_resume_requires_correct_range(tmp_path,monkeypatch):
    p=tmp_path/"models/test.gguf.part"
    p.parent.mkdir()
    p.write_bytes(b"ko")
    def get(url,**kw):
        assert kw["headers"]["Range"]=="bytes=2-5"
        return Reply(b"toba",206,2)
    installer(tmp_path,monkeypatch,get).install(item())
    assert not p.exists()
    assert p.with_suffix("").read_bytes()==b"kotoba"


def test_wrong_range_is_never_appended(tmp_path,monkeypatch):
    p=tmp_path/"models/test.gguf.part"
    p.parent.mkdir()
    p.write_bytes(b"ko")
    obj=installer(tmp_path,monkeypatch,lambda *a,**k:Reply(b"toba",206,1))
    with pytest.raises(SetupError):
        obj.install(item())
    assert p.read_bytes()==b"ko" and not p.with_suffix("").exists()


def test_http_200_after_partial_replaces_not_appends(tmp_path,monkeypatch):
    p=tmp_path/"models/test.gguf.part"
    p.parent.mkdir()
    p.write_bytes(b"ko")
    installer(tmp_path,monkeypatch,lambda *a,**k:Reply(b"kotoba")).install(item())
    assert p.with_suffix("").read_bytes()==b"kotoba"


@pytest.mark.parametrize("payload",[b"bad",b"broken",b"extra byte"])
def test_bad_download_preserves_prior_plan(tmp_path,monkeypatch,payload):
    obj=installer(tmp_path,monkeypatch,lambda *a,**k:Reply(payload))
    prior=tmp_path/"profile.json"
    Plan("lite").save(prior)
    monkeypatch.setattr(profiles,"CATALOG",[item()])
    with pytest.raises(SetupError):
        obj.run(Plan("pro"))
    assert active(prior)==Plan("lite")
    assert not (tmp_path/"models/test.gguf").exists()


def test_pause_keeps_only_complete_blocks(tmp_path,monkeypatch):
    obj=installer(tmp_path,monkeypatch,lambda *a,**k:Reply(b"kotoba"))
    obj.report=lambda title,detail,n,total:obj.cancel.set() if n else None
    with pytest.raises(Cancelled):
        obj.install(item())
    assert (tmp_path/"models/test.gguf.part").read_bytes()==b"koto"
    assert not (tmp_path/"models/test.gguf").exists()


def test_import_allows_only_catalog_paths(tmp_path,monkeypatch):
    old=tmp_path/"old"
    old.mkdir()
    (old/"test.gguf").write_bytes(b"kotoba")
    (old/"config.json").write_bytes(b"private")
    obj=installer(tmp_path,monkeypatch)
    obj.legacy=old
    obj.install(item())
    assert (tmp_path/"models/test.gguf").read_bytes()==b"kotoba"
    assert not (tmp_path/"models/config.json").exists()
    assert (old/"test.gguf").read_bytes()==b"kotoba"
    with pytest.raises(SetupError):
        obj.install({**item(),"dest":"../outside"})
    assert not (tmp_path.parent/"outside").exists()


def test_extracts_only_verified_executable(tmp_path,monkeypatch):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w") as z:
        z.writestr("../unrelated",b"do not install")
        z.writestr("some/file",b"hello")
    raw=stream.getvalue()
    spec=item(raw,member="some/file",installed_size=5,installed_sha256=SHA(b"hello"))
    obj=installer(tmp_path,monkeypatch,lambda *a,**k:Reply(raw))
    obj.install(spec)
    assert (tmp_path/"models/test.gguf").read_bytes()==b"hello"
    assert not list(tmp_path.rglob("unrelated"))
    installer(tmp_path,monkeypatch).install(spec)


def test_setup_lock_is_exclusive(tmp_path):
    path=tmp_path/"setup.lock"
    with exclusive(path):
        with pytest.raises(SetupError):
            with exclusive(path):
                pytest.fail("overlapped")
    with exclusive(path):
        pass


def test_choose_dedicated_gpu_over_shared_memory():
    listing = "Vulkan0  igpu  AMD Radeon Graphics, 24.0 GB, 23.0 GB free\nVulkan1 gpu RTX, 12.0 GB, 10.8 GB free"
    assert recommend(listing)[0]==Plan("pro",device="Vulkan1")
    assert recommend("Vulkan3 gpu Other card, 4.0 GB, 3.9 GB free")[0].tier=="standard"
    assert recommend("CPU cpu processor, 32.0 GB, 12.0 GB free")[0]==Plan("lite",device="cpu")


def test_profile_schema_and_coverage(tmp_path):
    groups=lambda tier,more=False:{i["group"] for i in Plan(tier,more).items()}
    assert groups("lite")=={"k2","small","tools"}
    assert groups("standard")=={"k2","haas","small","tools"}
    assert groups("pro",True)=={"k2","haas","large","tools","conf"}
    assert len(set(i["dest"] for i in CATALOG))==len(CATALOG)
    for i in CATALOG:
        assert all(u.startswith("https://") for u in i["urls"])
        assert len(i["sha256"])==64
        if "member" in i:
            assert len(i["installed_sha256"])==64 and i["installed_size"]>0
    assert not ready(Plan(),tmp_path)
    assert not ready(None,tmp_path)
    p=tmp_path/"profile.json"
    p.write_bytes(b'{"tier": "huge"}')
    assert active(p) is None
    with pytest.raises(ValueError):
        Plan("standard",device="--config")


def test_manifest_and_host_agree():
    import base64
    manifest=json.loads((ROOT/"extension/manifest.json").read_bytes())
    digest=hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()
    eid="".join(chr(ord("a")+int(c,16)) for c in digest[:32])
    assert eid==server.EXTENSION_ID
    assert server.ALLOWED_ORIGINS=={f"chrome-extension://{eid}"}
    assert host.HOST_NAME in (ROOT/"extension/background.js").read_text("utf8")
    assert manifest["version"]==__version__
    assert f'version = "{__version__}"' in (ROOT/"pyproject.toml").read_text("utf8")
    assert all((ROOT/"extension"/p).is_file() for p in manifest["icons"].values())


def test_cache_contains_no_cleartext_source(tmp_path):
    k="https://example.invalid/v?t=temporary-private-media-address|123|Japanese"
    cache.save(k,{"sentences":[],"title":"example-video-title"},tmp_path)
    content=next(tmp_path.glob("*.json")).read_text("utf8")
    assert "temporary-private-media-address" not in content
    assert "example-video-title" not in content
    assert cache.load(k,tmp_path)["sentences"]==[]
