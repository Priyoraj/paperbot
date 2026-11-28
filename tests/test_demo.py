"""The live demo (demo/paperbot_demo.py): the real Bot with the mailbox, the VPN and the
publishers simulated. The lookup services are answered here, so nothing reaches the internet."""
import json
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "scripts"))

import build_demo  # noqa: E402
import paperbot_demo as pd  # noqa: E402
from paperbot.resolve import ResolveError  # noqa: E402

ASHA = "asha@university.example"
NATURE = "10.1038/nature14539"
ELSEVIER = "10.1016/j.compeleceng.2023.108995"
CROSSREF = {
    NATURE: {"title": ["Deep learning"], "author": [{"family": "LeCun"}, {"family": "Bengio"}],
             "issued": {"date-parts": [[2015, 5]]}},
    ELSEVIER: {"title": ["Mobile app-based tomato disease identification"],
               "author": [{"family": "Nag"}, {"family": "Chanda"}],
               "issued": {"date-parts": [[2023]]}},
}
ATTENTION = {"title": "Attention Is All You Need", "year": 2017,
             "authors": [{"name": "Ashish Vaswani"}, {"name": "Noam Shazeer"}],
             "externalIds": {"ArXiv": "1706.03762", "DOI": "10.48550/arXiv.1706.03762"}}


class Reply:
    def __init__(self, status, data=None):
        self.status_code, self._data, self.headers = status, data, {}
        self.text = json.dumps(data) if data is not None else ""
        self.content = self.text.encode()

    def json(self):
        return self._data


class FakeHTTP:
    """Crossref, Semantic Scholar and Unpaywall, answering for the papers above."""

    def __init__(self, s2_busy=False):
        self.s2_busy = s2_busy
        self.urls = []

    def get(self, url, params=None, timeout=None, **kw):
        self.urls.append(url)
        if url.startswith("https://api.crossref.org/works/"):
            doi = url.split("/works/", 1)[1]
            return Reply(200, {"message": CROSSREF[doi]}) if doi in CROSSREF else Reply(404)
        if url.startswith("https://api.semanticscholar.org/"):
            if self.s2_busy:
                raise requests.ConnectionError("the browser couldn't reach it")
            if url.endswith("arXiv:1706.03762"):
                return Reply(200, ATTENTION)
            return Reply(404)
        if url.startswith("https://api.unpaywall.org/"):
            return Reply(200, {"oa_locations": []})
        return Reply(404)


@pytest.fixture
def demo(tmp_path):
    d = pd.Demo(tmp_path / "demo", http=FakeHTTP())
    yield d
    d.close()


def request(demo, *lines, who=("Asha Rao", ASHA)):
    body = "\n".join(lines) + "\n\n--\nSent with the paper request page"
    demo.send_request(who[0], who[1], body)
    return demo.check()


def to(state, address):
    return [m for m in state["mail"] if m["to"] == address]


def test_first_request_waits_for_the_owner(demo):
    s = request(demo, NATURE, "arXiv:1706.03762", ELSEVIER)
    assert [p["status"] for p in s["people"]] == ["pending"]
    assert to(s, ASHA) == []
    prompt, = to(s, pd.OWNER)
    assert "[ref:" in prompt["subject"] and ASHA in prompt["body"]
    assert s["requests"][0]["status"] == "held"
    assert demo.vpn.connected is False


def test_approved_papers_take_the_right_route(demo):
    request(demo, NATURE, "arXiv:1706.03762", ELSEVIER)
    s = demo.approve(ASHA)
    items = {it["raw"]: it for it in s["requests"][0]["items"]}
    arxiv, nature, elsevier = items["arXiv:1706.03762"], items[NATURE], items[ELSEVIER]
    assert arxiv["status"] == "sent" and arxiv["how"] == "free copy (arXiv)"
    assert arxiv["title"] == "Attention Is All You Need" and arxiv["link"].startswith("https://arxiv.org/pdf/")
    assert nature["status"] == "sent" and nature["how"] == "institute access (simulated)"
    assert elsevier["status"] == "manual" and "needs a person" in elsevier["reason"]
    assert [n["raw"] for n in s["needs_you"]] == [ELSEVIER]
    reply, = to(s, ASHA)
    assert [a["name"] for a in reply["attachments"]] == [
        "LeCun 2015 - Deep learning.pdf", "Vaswani 2017 - Attention Is All You Need.pdf"]
    assert "Priya will send it separately" in reply["body"]
    assert any("need you" in m["subject"] for m in to(s, pd.OWNER))
    assert demo.vpn.connected is False                      # connected for Nature, then off
    assert s["limits"]["today"] == 1                        # the free copy didn't count


def test_the_owner_downloads_a_needs_you_paper(demo):
    request(demo, ELSEVIER)
    item = demo.approve(ASHA)["needs_you"][0]
    s = demo.downloaded(item["id"])
    assert s["needs_you"] == []
    follow_up = to(s, ASHA)[-1]
    assert [a["how"] for a in follow_up["attachments"]] == ["downloaded by Priya (simulated)"]


def test_giving_up_tells_the_colleague(demo):
    request(demo, ELSEVIER)
    item = demo.approve(ASHA)["needs_you"][0]
    s = demo.give_up(item["id"])
    assert s["needs_you"] == [] and "couldn't get this one" in to(s, ASHA)[-1]["body"]


def test_the_owner_can_answer_by_email(demo):
    request(demo, NATURE)
    s = demo.reply_to_prompt(ASHA, "Yes")
    assert s["people"][0]["status"] == "approved"
    assert to(s, ASHA)[0]["attachments"]


def test_a_blocked_person_gets_nothing(demo):
    request(demo, NATURE)
    s = demo.block(ASHA)
    assert s["people"][0]["status"] == "denied" and to(s, ASHA) == []
    s = request(demo, NATURE)
    assert to(s, ASHA) == []


def test_busy_semantic_scholar_still_sends_the_arxiv_copy(tmp_path):
    demo = pd.Demo(tmp_path / "demo", http=FakeHTTP(s2_busy=True))
    request(demo, "arXiv:1706.03762")
    s = demo.approve(ASHA)
    demo.close()
    item = s["requests"][0]["items"][0]
    assert item["status"] == "sent" and item["how"] == "free copy (arXiv)"
    assert any("Semantic Scholar is busy" in e["text"] for e in s["events"])


def test_links_need_a_doi_in_the_demo(demo):
    with pytest.raises(ResolveError, match="Send its DOI"):
        demo.bot.resolver.by_url("https://example.org/some/paper")


def test_browser_errors_become_connection_errors(monkeypatch):
    http = pd.browser_session()
    assert "User-Agent" not in http.headers and "Accept-Encoding" not in http.headers

    def refuse(self, request, **kw):
        raise RuntimeError("NetworkError: Failed to execute 'send' on 'XMLHttpRequest'")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refuse)
    with pytest.raises(requests.ConnectionError, match="api.example.org"):
        http.get("https://api.example.org/x")


def test_colleague_needs_an_address_of_their_own(demo):
    with pytest.raises(ValueError):
        demo.send_request("Me", pd.OWNER, NATURE)


def test_the_built_request_page_sends_to_the_demo(tmp_path):
    build_demo.request_page(tmp_path)
    html = (tmp_path / "request.html").read_text(encoding="utf-8")
    assert f'"to": "{pd.OWNER}"' in html and '"name": "Priya"' in html
    assert html.rstrip().endswith('<script src="request-bridge.js"></script>\n</body>\n</html>')


def test_the_app_zip_has_the_engine_but_not_the_windows_app(tmp_path):
    build_demo.app_zip(tmp_path)
    import zipfile
    names = zipfile.ZipFile(tmp_path / "app.zip").namelist()
    assert "paperbot_demo.py" in names and "paperbot/pipeline.py" in names
    assert not [n for n in names if "/gui/" in n]
