import pytest

from app.config import Settings


@pytest.mark.parametrize(
    ("database_url", "expected"),
    [
        (
            "postgres://user:password@db.example.com/app",
            "postgresql+psycopg://user:password@db.example.com/app",
        ),
        (
            "postgresql://user:password@db.example.com/app",
            "postgresql+psycopg://user:password@db.example.com/app",
        ),
        (
            "postgresql+psycopg://user:password@db.example.com/app",
            "postgresql+psycopg://user:password@db.example.com/app",
        ),
        ("sqlite:///./tomato.db", "sqlite:///./tomato.db"),
    ],
)
def test_database_url_uses_psycopg3_for_postgres(database_url, expected):
    assert Settings(database_url=database_url).database_url == expected
