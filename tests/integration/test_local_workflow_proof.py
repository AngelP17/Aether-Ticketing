"""Disposable PostgreSQL + actual Uvicorn process, without dependency overrides."""
from __future__ import annotations

import io
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import httpx
import pytest
from openpyxl import load_workbook
from passlib.hash import bcrypt
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def _server(env: dict[str, str], log: Path) -> Iterator[httpx.Client]:
    # Bind first, and give Uvicorn the inherited listening socket. Avoid a free-port race.
    with socket.socket() as listener, log.open("w+") as output:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        port = listener.getsockname()[1]
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "apps.api.main:app", "--fd", str(fd)],
            cwd=ROOT,
            env=env,
            pass_fds=(fd,),
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as process:
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                    deadline = time.monotonic() + 20
                    while process.poll() is None and time.monotonic() < deadline:
                        try:
                            if client.get("/health", timeout=0.4).status_code == 200:
                                break
                        except httpx.TransportError:
                            pass
                        time.sleep(0.1)
                    else:
                        output.seek(0)
                        pytest.fail(f"Local API did not start: {output.read()[-4000:]}")
                    yield client
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def _login(client: httpx.Client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _body(response: httpx.Response, expected: int = 200) -> dict[str, object]:
    assert response.status_code == expected, response.text
    payload: dict[str, object] = response.json()
    assert "error" not in payload, payload
    return payload


def test_authenticated_ticket_report_and_replay_survive_api_restart(tmp_path: Path) -> None:
    url = os.environ.get("AETHER_PROOF_DATABASE_URL")
    if not url:
        pytest.skip("set AETHER_PROOF_DATABASE_URL to an empty disposable PostgreSQL database")
    database = make_url(url)
    assert database.get_backend_name() == "postgresql"
    assert database.host in {"localhost", "127.0.0.1", "::1"}
    assert database.database == "aether_proof"
    engine = create_engine(database, connect_args={"connect_timeout": 4})
    try:
        assert not inspect(engine).get_table_names(schema="public"), "proof database must be empty"
    finally:
        engine.dispose()

    password = secrets.token_urlsafe(18)
    users_file = tmp_path / "accounts.json"
    users_file.write_text(json.dumps({"users": [
        {
            "username": role,
            "role": role,
            "display_name": f"Proof {role}",
            "password_hash": bcrypt.hash(password),
        } for role in ("agent", "viewer")
    ]}), encoding="utf-8")
    env = {
        "PATH": os.defpath,
        "DATABASE_URL": url,
        "SECRET_KEY": secrets.token_urlsafe(48),
        "USERS_FILE": str(users_file),
        "ENV": "production",
        "DEBUG": "false",
        "DEMO_MODE": "false",
        "RATE_LIMIT_BACKEND": "memory",
    }
    title = "Synthetic proof: reconnect a field scanner"
    with _server(env, tmp_path / "initial-api.log") as api:
        assert api.get("/api/tickets").status_code == 401
        agent = _login(api, "agent", password)
        viewer = _login(api, "viewer", password)
        ticket_request = {
            "title": title,
            "priority": "High",
            "description": "Synthetic data",
            "site_id": "proof-warehouse",
            "requester": "proof-requester",
        }
        assert api.post("/api/tickets", headers=viewer, json=ticket_request).status_code == 403
        created = _body(api.post("/api/tickets", headers=agent, json=ticket_request), 201)
        ticket = created["ticket"]
        assert isinstance(ticket, dict)
        ticket_id = ticket["ticket_id"]
        assert isinstance(ticket_id, str)
        assert ticket["title"] == title
        assert ticket["status"] == "Open"
        moved = _body(api.put(f"/api/tickets/{ticket_id}/move", headers=agent,
                              json={"status": "Resolved"}))["ticket"]
        assert isinstance(moved, dict)
        assert moved["status"] == "Resolved"
        neighbor = _body(api.post(
            "/api/tickets", headers=agent,
            json={**ticket_request, "title": "Synthetic proof: related scanner ticket"},
        ), 201)["ticket"]
        assert isinstance(neighbor, dict) and neighbor["ticket_id"] != ticket_id
        decision = _body(api.post(f"/api/decisions/recompute/{ticket_id}", headers=agent))
        assert isinstance(decision["graph_degree"], int) and decision["graph_degree"] > 0
        decision_hash = decision["decision_hash"]
        assert isinstance(decision_hash, str) and len(decision_hash) == 64
        repeat = _body(api.post(f"/api/decisions/recompute/{ticket_id}", headers=agent))
        assert repeat["decision_hash"] == decision_hash

    with _server(env, tmp_path / "restarted-api.log") as api:
        viewer = _login(api, "viewer", password)
        replay = _body(api.get(f"/api/replay/{ticket_id}", headers=viewer))
        history = replay["decision_history"]
        assert isinstance(history, list) and len(history) >= 2
        assert all(entry["decision_hash"] == decision_hash for entry in history[-2:])
        events = replay["events"]
        assert isinstance(events, list)
        event_pairs = {(event["event_type"], event["actor_id"]) for event in events}
        assert {("ticket_created", "agent"), ("ticket_updated", "agent")} <= event_pairs

        response = api.get("/api/reports/excel?report_type=operational", headers=viewer)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        workbook = load_workbook(io.BytesIO(response.content), read_only=True, data_only=True)
        try:
            queue = workbook["Operational Queue"]
            rows = list(queue.values)
            assert rows[0][:4] == ("Ticket ID", "Title", "Status", "Priority")
            assert [row[:4] for row in rows[1:] if row[0] == ticket_id] == [
                (ticket_id, title, "Resolved", "High")
            ]
        finally:
            workbook.close()
