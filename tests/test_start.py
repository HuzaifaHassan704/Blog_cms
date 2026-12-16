"""First-run administrator credentials: no built-in default password."""

import importlib

import pytest

from scripts import create_admin as create_admin_script


@pytest.fixture
def start(monkeypatch):
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    return importlib.import_module("start")


def test_generates_a_random_one_time_password_when_none_is_given(start):
    email, first, generated = start.choose_admin_credentials(interactive=False)
    _, second, _ = start.choose_admin_credentials(interactive=False)
    assert generated is True and email == "admin@example.com"
    assert first != second and len(first) >= 12
    assert "StrongPass" not in first


def test_uses_environment_variables_without_generating(start, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "me@example.org")
    monkeypatch.setenv("ADMIN_PASSWORD", "MyOwnPassword!1")
    assert start.choose_admin_credentials(interactive=False) == ("me@example.org", "MyOwnPassword!1", False)


def test_prompts_in_a_terminal_and_hides_the_password(start, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "owner@example.org")
    monkeypatch.setattr(start.getpass, "getpass", lambda prompt: "TypedPassword!9")
    assert start.choose_admin_credentials(interactive=True) == ("owner@example.org", "TypedPassword!9", False)


def test_empty_password_answer_generates_one(start, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(start.getpass, "getpass", lambda prompt: "")
    email, password, generated = start.choose_admin_credentials(interactive=True)
    assert (email, generated) == ("admin@example.com", True) and len(password) >= 12


def test_generated_password_is_accepted_by_the_admin_script():
    from app.security import validate_password

    start_module = importlib.import_module("start")
    _, password, _ = start_module.choose_admin_credentials(interactive=False)
    assert validate_password(password) is None
    assert callable(create_admin_script.create_admin)


def test_demo_seed_refuses_to_invent_an_administrator(db):
    from scripts import seed_demo

    with pytest.raises(SystemExit, match="Create an administrator first"):
        seed_demo.seed()


def test_demo_seed_uses_the_existing_administrator(db, admin):
    from scripts import seed_demo

    assert seed_demo.seed() is True
    assert seed_demo.seed() is False  # second run changes nothing
