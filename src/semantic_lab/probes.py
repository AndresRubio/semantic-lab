"""One probe per service. A probe takes plain arguments, never raises and never puts a
credential in its result."""

from collections.abc import Iterable
from dataclasses import dataclass

import httpx

from semantic_lab import bolt, pg, redaction
from semantic_lab.config import Settings
from semantic_lab.semantic import token


@dataclass(frozen=True)
class Check:
    service: str
    ok: bool
    detail: str


def _failure(service: str, error: Exception, secrets: Iterable[str] = ()) -> Check:
    return Check(service, False, redaction.detail(error, secrets))


def postgres(dsn: str, timeout: float = 5.0) -> Check:
    try:
        with pg.connect(dsn, int(timeout)) as connection:
            connection.execute("select 1")
    except pg.ConnectError as error:
        return Check("postgres", False, str(error))
    except Exception as error:
        return Check("postgres", False, pg.detail(error, dsn))
    return Check("postgres", True, "select 1")


def neo4j(uri: str, user: str, password: str, timeout: float = 5.0) -> Check:
    try:
        with bolt.connect(uri, user, password, timeout) as driver:
            driver.execute_query("RETURN 1")
    except bolt.ConnectError as error:
        return Check("neo4j", False, str(error))
    except Exception as error:
        return Check("neo4j", False, bolt.detail(error, password))
    return Check("neo4j", True, "RETURN 1")


def cube(url: str, secret: str, client: httpx.Client, now: int) -> Check:
    try:
        ready = client.get(f"{url}/readyz")
        if ready.status_code != 200:
            return Check("cube", False, f"readyz: HTTP {ready.status_code}")
        meta = client.get(
            f"{url}/cubejs-api/v1/meta",
            headers={"Authorization": token.sign(secret, now)},
        )
        if meta.status_code != 200:
            return Check("cube", False, f"meta: HTTP {meta.status_code}")
        body = meta.json()
        cubes = body.get("cubes") if isinstance(body, dict) else None
        if not isinstance(cubes, list):
            return Check("cube", False, "meta: no cubes in the response")
    except Exception as error:
        return _failure("cube", error, [secret])
    return Check("cube", True, f"{len(cubes)} {'cube' if len(cubes) == 1 else 'cubes'}")


def ollama(url: str, model: str, client: httpx.Client) -> Check:
    try:
        response = client.get(f"{url}/api/tags")
        if response.status_code != 200:
            return Check("ollama", False, f"tags: HTTP {response.status_code}")
        names = {entry.get("name") for entry in response.json().get("models", [])}
    except Exception as error:
        return _failure("ollama", error)
    wanted = model if ":" in model else f"{model}:latest"
    if wanted not in names:
        return Check("ollama", False, f"model not pulled: {model}")
    return Check("ollama", True, f"model present: {model}")


def run(settings: Settings, client: httpx.Client, now: int, with_model: bool) -> list[Check]:
    """Every service probe in the order postgres, neo4j, cube, then ollama when asked."""
    checks = [
        postgres(settings.postgres_dsn),
        neo4j(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password),
        cube(settings.cube_url, settings.cube_secret, client, now),
    ]
    if with_model:
        checks.append(ollama(settings.ollama_url, settings.model, client))
    return checks
