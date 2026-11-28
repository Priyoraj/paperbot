"""PaperBot's live demo: the real PaperBot (paperbot.pipeline.Bot) with the mailbox, the
institute VPN and the publishers' sites simulated.

It runs in the visitor's browser under Pyodide (demo/worker.js), and in plain Python for the
tests (tests/test_demo.py).

real       reading the request, approving new people, identifying each paper (Crossref,
           Semantic Scholar), finding free copies (Unpaywall, Semantic Scholar, arXiv), the
           daily safety limits, and every email PaperBot writes
simulated  the mailbox (kept in memory), the VPN, and the publishers' sites: papers at IEEE
           Xplore, ScienceDirect, Taylor & Francis and Oxford Academic go to "Needs you", as in
           real use (those sites block automated browsers); the others are "downloaded" through
           the institute's access
not done   no PDF is downloaded or sent. A stand-in file takes its place, and the demo links to
           the free copy that PaperBot found.
"""
from __future__ import annotations

import logging
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from pathlib import Path
from urllib.parse import urlparse

import requests

from paperbot.config import Config
from paperbot.db import DB
from paperbot.mail import to_incoming
from paperbot.pipeline import TOKEN_RE, Bot, pdf_filename
from paperbot.publisher import FetchResult
from paperbot.resolve import Paper, ResolveError, Resolver, make_session
from paperbot.sources import OpenAccess

OWNER_NAME = "Priya"
OWNER = "priya.paperbot@example.org"     # the mailbox colleagues write to: not a real one
CONTACT = "paperbot-demo@example.org"    # given to Crossref and Unpaywall, as they ask
SUBJECT = "Paper request"

# The PDF itself is never fetched: this file stands in for it, so the rest runs as usual.
STAND_IN = (b"%PDF-1.4\n% PaperBot demo: this file stands in for the real PDF\n"
            + b"%" * 2048 + b"\n%%EOF\n")

# Sites that block automated browsers, so their papers need a person (README, "Notes from
# testing"). The demo treats every other publisher as one PaperBot can download from.
NEEDS_A_PERSON = {"10.1109": "IEEE Xplore", "10.1016": "ScienceDirect",
                  "10.1080": "Taylor & Francis", "10.1093": "Oxford Academic"}

FREE = {"unpaywall": "free copy (Unpaywall)", "semantic_scholar": "free copy (Semantic Scholar)",
        "arxiv": "free copy (arXiv)", "europepmc": "free copy (Europe PMC)"}

log = logging.getLogger("paperbot.demo")


class _BrowserSession(requests.Session):
    """In the browser, requests go through the page's own fetching (pyodide_http). When the
    browser refuses or loses a request it raises a JavaScript error, not one of requests' own;
    this turns it back into the ConnectionError PaperBot expects and handles. (A service that
    answers "busy" without the header that lets web pages read the answer shows up this way.)"""

    def send(self, request, **kwargs):
        try:
            return super().send(request, **kwargs)
        except requests.RequestException:
            raise
        except Exception as exc:  # noqa: BLE001 - pyodide.ffi.JsException
            host = urlparse(request.url).hostname
            raise requests.ConnectionError(f"the browser couldn't reach {host}",
                                           request=request) from exc


def browser_session() -> requests.Session:
    """PaperBot's HTTP session, for a web page. The browser doesn't let a page set these
    headers; without them the lookups are plain cross-site GETs, which Crossref, Unpaywall and
    Semantic Scholar allow."""
    http = _BrowserSession()
    http.headers.update(make_session(CONTACT).headers)
    for name in ("User-Agent", "Accept-Encoding", "Connection"):
        http.headers.pop(name, None)
    return http


def _parse(raw: bytes) -> EmailMessage:
    return BytesParser(policy=policy.default).parsebytes(raw)


def _address(header) -> str:
    return parseaddr(str(header or ""))[1].strip().lower()


class DemoMail:
    """The mailbox. What colleagues send lands in `inbox`; what PaperBot sends is kept in
    `sent`, and mail to the owner lands in the inbox too, as Gmail does."""

    def __init__(self, owner: str):
        self.owner = owner
        self.inbox: list[EmailMessage] = []
        self.sent: list[EmailMessage] = []

    def fetch(self, since_days, wanted):
        return [to_incoming(m) for m in self.inbox if wanted(m)]

    def send(self, msg) -> None:
        msg = _parse(msg.as_bytes())
        self.sent.append(msg)
        if _address(msg["To"]) == self.owner:
            self.inbox.append(msg)

    def deliver(self, name: str, address: str, subject: str, body: str,
                in_reply_to: str | None = None) -> EmailMessage:
        m = EmailMessage()
        m["From"] = formataddr((name, address))
        m["To"] = formataddr((OWNER_NAME, self.owner))
        m["Subject"] = subject
        m["Date"] = formatdate(localtime=True)
        m["Message-ID"] = make_msgid(domain=address.rsplit("@", 1)[-1] or "example.org")
        if in_reply_to:
            m["In-Reply-To"] = m["References"] = in_reply_to
        m.set_content(body)
        msg = _parse(m.as_bytes())
        self.inbox.append(msg)
        return msg


class DemoVpn:
    """The institute VPN, simulated: it only remembers whether it is "connected"."""

    def __init__(self, say):
        self.connected = False
        self.say = say

    def is_connected(self) -> bool:
        return self.connected

    def connect(self) -> None:
        self.connected = True
        self.say("Institute VPN connected (simulated)", "vpn")

    def disconnect(self) -> None:
        self.connected = False
        self.say("Institute VPN disconnected (simulated)", "vpn")


class DemoPublisher:
    """The publishers' sites, simulated (the app drives Edge or Chrome on them)."""

    def __init__(self, vpn: DemoVpn, say):
        self.vpn, self.say = vpn, say

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def fetch(self, paper: Paper) -> FetchResult:
        assert self.vpn.connected, "publisher site used without the VPN"
        doi = (paper.doi or "").lower()
        if not doi:
            return FetchResult("failed", reason="no DOI to find the publisher's page")
        url = f"https://doi.org/{doi}"
        site = NEEDS_A_PERSON.get(doi.split("/")[0])
        if site:
            self.say(f"{site} shows its 'are you human?' check for {doi}: PaperBot leaves "
                     "it for you (simulated)", "publisher")
            return FetchResult("blocked", reason=f"{site} blocks automated browsers", url=url)
        self.say(f"Downloaded {doi} from the publisher's site through the institute's access "
                 "(simulated)", "publisher")
        return FetchResult("ok", STAND_IN, url=url)


class BrowserResolver(Resolver):
    """Identifies papers as the app does, except for the two lookups a web page can't make."""

    def __init__(self, *args, say=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.say = say or (lambda text, kind="info": None)

    def by_arxiv(self, arxiv_id: str) -> Paper:
        # arXiv's own API doesn't answer web pages (no CORS); Semantic Scholar has the record.
        try:
            r = self._get(f"https://api.semanticscholar.org/graph/v1/paper/arXiv:{arxiv_id}",
                          params={"fields": "title,authors,year,externalIds"})
        except ResolveError:
            r = None
        if r is not None and r.status_code == 404:
            raise ResolveError("no arXiv paper with this id")
        if r is None or r.status_code != 200:
            # Semantic Scholar is busy (it often is, for visitors without an API key). An arXiv
            # id is unambiguous and the free copy is at arXiv, so carry on without the title.
            self.say(f"Semantic Scholar is busy, so the title of arXiv:{arxiv_id} is left out "
                     "(the app reads it from arXiv)", "info")
            return Paper(arxiv_id=arxiv_id)
        data = r.json()
        names = [a.get("name") or "" for a in data.get("authors") or []]
        first = names[0].split()[-1] if names and names[0].strip() else None
        doi = (data.get("externalIds") or {}).get("DOI") or ""
        return Paper(arxiv_id=arxiv_id,
                     doi=None if not doi or doi.lower().startswith("10.48550/") else doi.lower(),
                     title=data.get("title"),
                     authors=f"{first} et al." if len(names) > 1 else first,
                     year=data.get("year"))

    def by_url(self, url: str) -> Paper:
        # The app opens the page to read the paper's details; a web page isn't allowed to.
        raise ResolveError("the demo can't open other web pages (browsers don't allow it); "
                           "the app reads the page to find the paper. Send its DOI instead")


class DemoOpenAccess(OpenAccess):
    """Finds free copies exactly as the app does; only the download is left out, and the
    address of the copy is kept so the demo can link to it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._lists: list[tuple[set[str], list]] = []
        self.found: dict[str, str] = {}      # DOI or arXiv id -> the free copy "downloaded"

    def candidates(self, paper: Paper):
        out = super().candidates(paper)
        keys = {k.lower() for k in (paper.doi, paper.arxiv_id) if k}
        self._lists.append((keys, out))
        return out

    def download(self, url: str) -> bytes | None:
        for keys, cands in self._lists:
            if any(c.url == url for c in cands):
                for k in keys:
                    self.found[k] = url
        return STAND_IN


class _Events(logging.Handler):
    """PaperBot's own log lines, shown in the demo's activity list."""

    def __init__(self, say):
        super().__init__(logging.INFO)
        self.say = say

    def emit(self, record):
        if record.name != log.name:
            self.say(record.getMessage(), "log")


class Demo:
    def __init__(self, home: Path | str, http=None, on_event=None):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []
        self.on_event = on_event
        self.cfg = Config(owner_name=OWNER_NAME, owner_email=OWNER, mail_username=OWNER,
                          path=self.home / "config.toml", contact_email=CONTACT,
                          vpn_name="Institute VPN", notify_desktop=False)
        http = http or make_session(CONTACT)
        self.mail = DemoMail(OWNER)
        self.vpn = DemoVpn(self.say)
        self.oa = DemoOpenAccess(http, CONTACT, timeout=30)
        self.db = DB(self.home / "paperbot.db")
        self.bot = Bot(self.cfg, self.db, self.mail, BrowserResolver(http, timeout=30,
                                                                     say=self.say),
                       self.oa, self.vpn, lambda: DemoPublisher(self.vpn, self.say))
        root = logging.getLogger("paperbot")
        for h in [h for h in root.handlers if isinstance(h, _Events)]:
            root.removeHandler(h)       # an earlier demo's ("Start over")
        self._events = _Events(self.say)
        root.addHandler(self._events)
        root.setLevel(logging.INFO)

    def close(self) -> None:
        logging.getLogger("paperbot").removeHandler(self._events)
        self.db.close()

    def say(self, text: str, kind: str = "info") -> None:
        event = {"at": datetime.now().strftime("%H:%M:%S"), "text": text, "kind": kind}
        self.events.append(event)
        if self.on_event:
            self.on_event(event)

    # ---- what the visitor does ---------------------------------------------------------
    def send_request(self, name: str, address: str, body: str, subject: str = SUBJECT) -> dict:
        """A colleague's request email arrives in the mailbox (from the request page)."""
        address = address.strip().lower()
        if "@" not in address or address == OWNER:
            raise ValueError("Please give the colleague an email address of their own.")
        self.mail.deliver(name.strip() or address.split("@")[0], address, subject, body)
        self.say(f"New email from {name or address}: \"{subject}\"", "mail")
        return self.state()

    def check(self) -> dict:
        """What the app does every 10 minutes: read the mailbox and work on what came in."""
        self.say("PaperBot checks the mailbox", "step")
        self.bot.run_once()
        self.say("Check finished", "step")
        return self.state()

    def approve(self, email: str) -> dict:
        self.bot.decide(email, True)
        self.say(f"You approved {email}", "you")
        return self.check()

    def block(self, email: str) -> dict:
        self.bot.decide(email, False)
        self.say(f"You blocked {email}: their requests are ignored", "you")
        return self.check()

    def reply_to_prompt(self, email: str, answer: str = "Yes") -> dict:
        """The owner answers PaperBot's "new person" email instead of pressing Approve."""
        prompt = next((m for m in reversed(self.mail.sent)
                       if _address(m["To"]) == OWNER and TOKEN_RE.search(str(m["Subject"]))
                       and email.lower() in m.get_body(("plain",)).get_content().lower()), None)
        if prompt is None:
            raise ValueError(f"There's no email about {email} to answer.")
        quoted = "\n".join("> " + line for line in
                           prompt.get_body(("plain",)).get_content().splitlines()[:6])
        self.mail.deliver(OWNER_NAME, OWNER, "Re: " + str(prompt["Subject"]),
                          f"{answer}\n\nOn {prompt['Date']}, PaperBot wrote:\n{quoted}\n",
                          in_reply_to=str(prompt["Message-ID"]))
        self.say(f"You replied \"{answer}\" to PaperBot's email about {email}", "you")
        return self.check()

    def downloaded(self, item_id: int) -> dict:
        """The owner downloaded a "Needs you" paper by hand; PaperBot emails it on."""
        self.say(f"You downloaded paper #{item_id} by hand (simulated)", "you")
        self.bot.attach(int(item_id), STAND_IN)
        return self.state()

    def give_up(self, item_id: int) -> dict:
        self.bot.give_up([int(item_id)])
        self.say(f"You gave up on paper #{item_id}; the colleague is told", "you")
        return self.state()

    # ---- what the page shows -----------------------------------------------------------
    def _how(self, row) -> tuple[str, str]:
        """How a paper was (or will be) obtained, and a link to look at it."""
        key = (row["doi"] or row["arxiv_id"] or "").lower()
        doi_link = f"https://doi.org/{row['doi']}" if row["doi"] else ""
        source = row["source"] or ""
        if source in FREE:
            how = FREE[source]
            if row["version"] not in (None, "publishedVersion"):
                how += ", author's manuscript"
            return how, self.oa.found.get(key) or doi_link
        if source == "publisher":
            return "institute access (simulated)", doi_link
        if source in ("manual", "attach"):
            return f"downloaded by {OWNER_NAME} (simulated)", doi_link
        if row["arxiv_id"] and not doi_link:
            return "", f"https://arxiv.org/abs/{row['arxiv_id']}"
        return "", doi_link

    def _item(self, row) -> dict:
        how, link = self._how(row)
        return {"id": row["id"], "raw": row["raw"], "kind": row["kind"], "title": row["title"],
                "authors": row["authors"], "year": row["year"], "doi": row["doi"],
                "arxiv": row["arxiv_id"], "status": row["status"], "reason": row["reason"],
                "how": how, "link": link}

    def _mail(self, n: int, m: EmailMessage) -> dict:
        body = m.get_body(("plain",))
        files = {}
        for req in self.db.recent_requests(100):
            for row in self.db.items_for(req["id"]):
                if row["pdf_path"]:
                    files[pdf_filename(row).lower()] = self._how(row)
        attachments = []
        for part in m.iter_attachments():
            name = part.get_filename() or "file"
            how, link = files.get(name.lower(), ("", ""))
            attachments.append({"name": name, "how": how, "link": link})
        return {"n": n, "to": _address(m["To"]), "from": str(m["From"]),
                "subject": str(m["Subject"]), "date": str(m["Date"]),
                "body": body.get_content() if body else "", "attachments": attachments,
                "to_owner": _address(m["To"]) == OWNER}

    def state(self) -> dict:
        db, cfg = self.db, self.cfg
        requests = []
        for req in db.recent_requests(30):
            requests.append({"id": req["id"], "sender": req["sender"],
                             "name": req["sender_name"], "status": req["status"],
                             "created": req["created_at"],
                             "items": [self._item(r) for r in db.items_for(req["id"])
                                       if r["status"] != "dropped"]})
        people = [{"email": p["email"], "name": p["name"], "status": p["status"],
                   "today": db.delivered_today(p["email"])} for p in db.people()]
        return {
            "owner": {"name": OWNER_NAME, "email": OWNER},
            "people": people,
            "requests": requests,
            "needs_you": [dict(self._item(r), sender=r["sender"], sender_name=r["sender_name"])
                          for r in db.owner_todo()],
            "limits": {"today": db.downloads_today(), "day_cap": cfg.daily_ceiling,
                       "colleague_cap": cfg.colleague_ceiling, "hour": db.downloads_last_hour(),
                       "hour_cap": cfg.hourly_cap, "person_cap": cfg.per_person_cap},
            "mail": [self._mail(n, m) for n, m in enumerate(self.mail.sent)],
            "events": self.events[-200:],
        }
