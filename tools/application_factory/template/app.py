"""Loopback-only synthetic equipment review web app and backup commands."""

import argparse
import hashlib
import hmac
import json
import os
import re
import socket
import time
import uuid
from email import policy
from email.parser import BytesParser
from html import escape
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import copyfileobj
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape as xml_escape

from store import MAX_UPLOAD, Problem, Store, digest

HERE = Path(__file__).resolve().parent
CASE = re.compile(r"/admin/cases/([0-9a-f]{32})(?:/(image|pdf|revise|approve))?")
CSP = "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' blob:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


def page(title, body, *, site, canonical="", description=""):
    meta = (
        f'<meta name="description" content="{escape(description)}"><link rel="canonical" href="{escape(canonical)}">'
        if canonical else '<meta name="robots" content="noindex, nofollow">'
    )
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{escape(title)}</title>{meta}<link href="/style.css" rel="stylesheet"></head>'
            f'<body><header><a href="/">{escape(site)}</a><a href="/admin">Reviewer sign-in</a></header>'
            f'<main>{body}</main><footer>Synthetic equipment review</footer></body></html>')


class Handler(BaseHTTPRequestHandler):
    server_version = "EquipmentReview/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, _format, *_args):
        # The default logger includes private case URLs. Keep HTTP bodies and paths out of logs.
        pass

    def _reply(self, status, content=b"", mime="text/html; charset=utf-8", *, public=False, **headers):
        if isinstance(content, str):
            content = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store" if not public else "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        if not public or self.server.preview:
            self.send_header("X-Robots-Tag", "noindex, nofollow")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(content)

    def _page(self, title, body, *, status=200, public=False, **headers):
        spec = self.server.spec
        canonical = spec["canonical"] if public else ""
        self._reply(status, page(title, body, site=self.server.spec["title"], canonical=canonical,
                                 description=spec["description"]), public=public, **headers)

    def _redirect(self, target, **headers):
        self._reply(303, Location=target, **headers)

    def _cookie_value(self):
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        value = cookie.get(self.server.cookie)
        return value.value if value else ""

    def _sign(self, value):
        return hmac.new(self.server.key, value.encode(), hashlib.sha256).hexdigest()

    def _session(self):
        token = self._cookie_value()
        if not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{32}\.[a-f0-9]{64}", token):
            return ""
        expires, nonce, signature = token.split(".")
        if int(expires) > time.time() and hmac.compare_digest(signature, self._sign(f"session:{expires}.{nonce}")):
            return nonce
        return ""

    def _cookie(self, value, lifetime):
        return f"{self.server.cookie}={value}; Path=/admin; Max-Age={lifetime}; HttpOnly; SameSite=Strict"

    def _approve_form(self, ident, revision, report, nonce):
        hidden = (f'<input type="hidden" name="revision" value="{revision}">'
                  f'<input type="hidden" name="csrf" value="{self._sign("csrf:" + nonce)}">')
        return f"""
        <section class="panel"><h2>Edit report</h2><form action="/admin/cases/{ident}/revise" method="post">
        {hidden}<label for="report">Report text</label><textarea id="report" name="report" maxlength="1500" required>{escape(report)}</textarea>
        <button>Save new revision</button></form></section>
        <form action="/admin/cases/{ident}/approve" method="post">{hidden}<button>Approve revision {revision}</button></form>
        """

    def _home(self):
        title = escape(self.server.spec["title"])
        desc = escape(self.server.spec["description"])
        self._page(self.server.spec["title"], f"""
        <section class="intro"><h1>{title}</h1><p>{desc}</p></section>
        <section class="panel" aria-labelledby="intake"><h2 id="intake">Submit equipment for review</h2>
        <form id="intake-form" action="/intake" method="post" enctype="multipart/form-data">
          <input name="request_key" type="hidden" value="{uuid.uuid4().hex}">
          <label for="equipment">Equipment name</label>
          <input id="equipment" name="equipment" required maxlength="70" placeholder="Training monitor arm">
          <label for="image">Equipment image</label>
          <input id="image" name="image" type="file" accept="image/jpeg,image/png" required aria-describedby="image-help">
          <p id="image-help">Use an image of synthetic equipment. JPEG or PNG, up to 2 MiB and 4 megapixels.</p>
          <div id="editor" hidden>
            <img id="image-preview" alt="Preview of the selected equipment image">
            <button id="rotate" type="button" class="secondary">Rotate image</button>
          </div>
          <label for="notes">Review notes</label>
          <textarea id="notes" name="notes" required maxlength="500" placeholder="Describe what you want the reviewer to check."></textarea>
          <label class="check"><input name="consent" type="checkbox" value="yes" required>
            I confirm this is synthetic equipment data and contains no personal information.</label>
          <button>Submit for review</button><p id="feedback" role="status"></p>
        </form></section><script src="/editor.js" defer></script>""", public=True)

    def _admin(self, path):
        nonce = self._session()
        if not nonce:
            if path == "/admin":
                self._page("Reviewer sign-in", """
                    <section class="panel"><h1>Reviewer sign-in</h1><form method="post" action="/admin/login">
                    <label for="password">Reviewer access key</label>
                    <input id="password" name="password" type="password" autocomplete="current-password" required>
                    <button>Sign in</button></form></section>
                """)
                return
            raise Problem("Reviewer authentication required.", 401)
        if path == "/admin":
            rows = "".join(f'<tr><td><a href="/admin/cases/{row["id"]}">{escape(row["equipment"])}</a></td>'
                           f'<td>{row["status"].capitalize()}</td><td>{row["current_revision"]}</td></tr>'
                           for row in self.server.store.list_cases())
            csrf = self._sign("csrf:" + nonce)
            self._page("Review dashboard", f"""
                <h1>Review dashboard</h1><section class="panel"><h2>Recent cases</h2>
                <table><thead><tr><th scope="col">Equipment</th><th scope="col">Status</th>
                <th scope="col">Revision</th></tr></thead><tbody>{rows}</tbody></table></section>
                <form method="post" action="/admin/logout"><input type="hidden" name="csrf" value="{csrf}">
                <button class="secondary">Sign out</button></form>""")
            return
        match = CASE.fullmatch(path)
        if match is None:
            raise Problem("Page not found.", 404)
        ident, action = match.groups()
        if action in {"image", "pdf"}:
            data, sha = self.server.store.download(ident, action)
            extension = "jpg" if action == "image" else "pdf"
            mime = "image/jpeg" if action == "image" else "application/pdf"
            self._reply(200, data, mime, ETag=f'"{sha}"', Content_Disposition=f'attachment; filename="case.{extension}"')
            return
        if action:
            raise Problem("Use the review form to change this case.", 405)
        case, revisions, approvals = self.server.store.details(ident)
        latest = case["current_revision"]
        history = "".join(
            f'<li>Revision {row["revision"]} · {"Revoked" if row["revoked"] else "Approved"} · '
            f'Test receipt {row["status"]} <code>{escape(row["id"])}</code></li>' for row in approvals
        )
        past = "".join(f'<details><summary>Revision {row["number"]}</summary>'
                       f'<pre>{escape(row["report"])}</pre></details>' for row in revisions)
        actions = ""
        if case["status"] in {"review", "approved"}:
            current = revisions[0]["report"]
            actions = (f'<p><a href="/admin/cases/{ident}/image">Download edited image</a></p>'
                       f'{self._approve_form(ident, latest, current, nonce)}')
            if case["status"] == "approved":
                actions += f'<p><a href="/admin/cases/{ident}/pdf">Download approved PDF</a></p>'
        self._page("Review case", f'<p><a href="/admin">All cases</a></p><h1>{escape(case["equipment"])}</h1>'
                   f'<p>Case <code>{ident}</code> · {case["status"].capitalize()}</p>{actions}'
                   f'<section class="panel"><h2>Revision history</h2>{past or "<p>No revisions yet.</p>"}'
                   f'<h2>Approvals and test receipts</h2><ul>{history}</ul></section>')

    def _get(self):
        path = urlsplit(self.path).path
        if path == "/":
            self._home()
        elif path in {"/style.css", "/editor.js"}:
            mime = "text/css" if path.endswith(".css") else "text/javascript"
            self._reply(200, (HERE / path[1:]).read_bytes(), mime, public=True)
        elif path == "/robots.txt":
            sitemap = "" if self.server.preview else f"Sitemap: {self.server.spec['canonical']}sitemap.xml\n"
            self._reply(200, f"User-agent: *\nAllow: /\n{sitemap}", "text/plain", public=True)
        elif path == "/sitemap.xml":
            url = "" if self.server.preview else f"<url><loc>{xml_escape(self.server.spec['canonical'])}</loc></url>"
            self._reply(200, f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{url}</urlset>',
                        "application/xml", public=True)
        elif path == "/admin" or path.startswith("/admin/"):
            self._admin(path)
        else:
            raise Problem("Page not found.", 404)

    def _require_origin(self):
        if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            raise Problem("Submit the form from this installation.", 403)

    def _read_form(self, multipart):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise Problem("Send a bounded form body.", 411)
        size = self.headers["Content-Length"]
        if not re.fullmatch(r"[0-9]{1,9}", size) or not 0 < int(size) <= (MAX_UPLOAD + 16384 if multipart else 8192):
            raise Problem("The form is too large.", 413)
        content_type = self.headers.get("Content-Type", "")
        if "\r" in content_type or "\n" in content_type or not content_type.isascii():
            raise Problem("Invalid form content type.", 415)
        content = self.rfile.read(int(size))
        if len(content) != int(size):
            raise Problem("Incomplete form.")
        if not multipart and content_type == "application/x-www-form-urlencoded":
            try:
                parsed = parse_qs(content.decode("ascii"), keep_blank_values=True, max_num_fields=4, errors="strict")
                if all(len(values) == 1 for values in parsed.values()):
                    return {name: values[0] for name, values in parsed.items()}
            except (UnicodeError, ValueError):
                pass
        if multipart and content_type.startswith("multipart/form-data;"):
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + content)
            fields = {}
            allowed = {"request_key", "equipment", "notes", "consent", "image"}
            if not message.is_multipart() or message.defects:
                raise Problem("Invalid multipart form.")
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if (name not in allowed or name in fields or part.is_multipart() or part.defects
                        or part.get_content_disposition() != "form-data" or part.get("Content-Transfer-Encoding")):
                    raise Problem("Invalid or repeated intake field.")
                data = part.get_payload(decode=True)
                if data is None:
                    raise Problem("Invalid intake field.")
                try:
                    fields[name] = data if name == "image" else data.decode("utf-8")
                except UnicodeError as exc:
                    raise Problem("Invalid intake field encoding.") from exc
            return fields
        raise Problem("Unrecognized form encoding.", 415)

    def _post(self):
        path = urlsplit(self.path).path
        self._require_origin()
        if path == "/intake":
            fields = self._read_form(True)
            ident, created = self.server.store.receive(
                fields.get("request_key", ""), fields.get("equipment", ""), fields.get("notes", ""),
                fields.get("consent", ""), fields.get("image", b""),
            )
            self.server.store.process(ident)
            status = 201 if created else 200
            if self.headers.get("Accept") == "application/json":
                self._reply(status, json.dumps({"case_id": ident, "created": created}), "application/json")
            else:
                self._page("Submission received", f'<h1>Submission received</h1><p>Case reference <code>{ident}</code>.</p>',
                           status=status)
            return
        if path == "/admin/login":
            fields = self._read_form(False)
            if not hmac.compare_digest(fields.get("password", "").encode(), self.server.key):
                raise Problem("Invalid reviewer access key.", 401)
            expires = int(time.time() + 3600)
            value = f"{expires}.{uuid.uuid4().hex}"
            self._redirect("/admin", Set_Cookie=self._cookie(f'{value}.{self._sign("session:" + value)}', 3600))
            return
        if path == "/admin/logout" or CASE.fullmatch(path):
            nonce = self._session()
            if not nonce:
                raise Problem("Reviewer authentication required.", 401)
            fields = self._read_form(False)
            if not hmac.compare_digest(fields.get("csrf", "").encode(), self._sign("csrf:" + nonce).encode()):
                raise Problem("The review form expired. Reload it before proceeding.", 403)
            if path == "/admin/logout":
                self._redirect("/admin", Set_Cookie=self._cookie("", 0))
                return
            ident, action = CASE.fullmatch(path).groups()
            revision = fields.get("revision", "")
            if not re.fullmatch(r"[1-9][0-9]{0,7}", revision):
                raise Problem("Invalid revision.")
            if action == "revise":
                self.server.store.revise(ident, int(revision), fields.get("report", ""))
            elif action == "approve":
                self.server.store.approve(ident, int(revision))
            else:
                raise Problem("Unsupported case action.", 405)
            self._redirect(f"/admin/cases/{ident}")
            return
        raise Problem("Page not found.", 404)

    def _handle(self, action):
        host = self.headers.get("Host", "")
        if not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host):
            self._page("Request refused", "<h1>Use the local installation address</h1>", status=421)
            return
        try:
            action()
        except Problem as exc:
            if self.headers.get("Accept") == "application/json":
                self._reply(exc.status, json.dumps({"error": str(exc)}), "application/json")
            else:
                label = HTTPStatus(exc.status).phrase
                self._page(label, f'<h1>{label}</h1><p>{escape(str(exc))}</p><a href="/">Return to the start page</a>',
                           status=exc.status)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True

    def do_GET(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--data", required=True, type=Path)
    commands = options.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8061)
    serve.add_argument("--bind", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    serve.add_argument("--key-file", required=True, type=Path)
    serve.add_argument("--target-snapshot", action="store_true", help="Render target SEO metadata on loopback for acceptance.")
    commands.add_parser("verify")
    commands.add_parser("backup").add_argument("snapshot", type=Path)
    commands.add_parser("restore").add_argument("snapshot", type=Path)
    args = options.parse_args()
    if args.command == "restore":
        args.data.mkdir(mode=0o700)
        target = args.data / "cases.sqlite3"
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output, args.snapshot.open("rb") as source:
            copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
        # Check for the expected schema and bytes before the Store constructor can create anything.
        if not target.stat().st_size:
            raise ValueError("The snapshot is empty.")
        print(json.dumps(Store(args.data, create=False).verify(), sort_keys=True))
        return
    store = Store(args.data, create=args.command == "serve")
    if args.command == "verify":
        print(json.dumps(store.verify(), sort_keys=True))
    elif args.command == "backup":
        store.snapshot(args.snapshot)
        print(json.dumps({"snapshot_sha256": digest(args.snapshot.read_bytes())}))
    else:
        key = args.key_file.read_bytes().strip()
        if not re.fullmatch(rb"[a-f0-9]{64}", key):
            raise ValueError("Provision a random 32-byte hex reviewer key.")
        store.recover()
        with ThreadingHTTPServer((args.bind, args.port), Handler) as server:
            server.key = key
            server.store = store
            server.cookie = f"review_{store.identity}"
            server.spec = json.loads((HERE / "site.json").read_text(encoding="utf-8"))
            server.preview = not args.target_snapshot
            print(json.dumps({"status": "ready", "port": server.server_port, "installation": store.identity}), flush=True)
            server.serve_forever()


if __name__ == "__main__":
    main()
