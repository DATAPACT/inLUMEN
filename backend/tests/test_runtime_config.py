import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime_config import add_cors_headers, validate_cors_configuration  # noqa: E402

ORIGIN = "https://frontend.example.com"


class _Headers(dict):
    def add(self, name, value):
        self[name] = value


class _Response:
    def __init__(self):
        self.headers = _Headers()


def _local_mode_without_origins():
    environment = {key: value for key, value in os.environ.items() if key != "CORS_ALLOWED_ORIGINS"}
    environment["AUTH_ENABLED"] = "false"
    return patch.dict(os.environ, environment, clear=True)


class RuntimeConfigCorsTest(unittest.TestCase):
    def test_adds_permissive_cors_headers(self):
        with _local_mode_without_origins():
            response = add_cors_headers(_Response(), ORIGIN)

        self.assertEqual("*", response.headers["Access-Control-Allow-Origin"])
        self.assertEqual(
            "GET, POST, PUT, PATCH, DELETE, OPTIONS",
            response.headers["Access-Control-Allow-Methods"],
        )
        self.assertEqual(
            "Content-Type, Authorization, X-InLumen-Workspace-Id, If-Match, X-Request-ID",
            response.headers["Access-Control-Allow-Headers"],
        )
        self.assertEqual("Origin", response.headers["Vary"])

    def test_empty_value_in_local_mode_allows_every_origin(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "false", "CORS_ALLOWED_ORIGINS": " "}):
            response = add_cors_headers(_Response(), ORIGIN)
        self.assertEqual("*", response.headers["Access-Control-Allow-Origin"])

    def test_with_authentication_an_unset_value_allows_no_origin(self):
        for value in (None, "", " , "):
            environment = {key: item for key, item in os.environ.items() if key != "CORS_ALLOWED_ORIGINS"}
            environment["AUTH_ENABLED"] = "true"
            if value is not None:
                environment["CORS_ALLOWED_ORIGINS"] = value
            with self.subTest(value=value), patch.dict(os.environ, environment, clear=True):
                response = add_cors_headers(_Response(), ORIGIN)
                self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_a_listed_origin_is_echoed_and_others_are_not(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "true", "CORS_ALLOWED_ORIGINS": f"{ORIGIN}, https://b.example"}):
            allowed = add_cors_headers(_Response(), ORIGIN)
            other = add_cors_headers(_Response(), "https://evil.example")
        self.assertEqual(ORIGIN, allowed.headers["Access-Control-Allow-Origin"])
        self.assertNotIn("Access-Control-Allow-Origin", other.headers)


class CorsStartupCheckTest(unittest.TestCase):
    def test_authentication_without_origins_refuses_to_start(self):
        for value in ("", "  "):
            with self.subTest(value=value), patch.dict(
                os.environ, {"AUTH_ENABLED": "true", "CORS_ALLOWED_ORIGINS": value}
            ):
                with self.assertRaisesRegex(RuntimeError, "CORS_ALLOWED_ORIGINS must be set"):
                    validate_cors_configuration()

    def test_authentication_with_origins_starts(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "true", "CORS_ALLOWED_ORIGINS": ORIGIN}):
            validate_cors_configuration()

    def test_local_mode_starts_without_origins(self):
        with _local_mode_without_origins():
            validate_cors_configuration()

    def test_the_gateway_start_up_check_includes_cors(self):
        from auth.auth_middleware import validate_production_auth_configuration

        with patch.dict(os.environ, {"AUTH_ENABLED": "true", "APP_ENV": "development", "CORS_ALLOWED_ORIGINS": ""}):
            with self.assertRaisesRegex(RuntimeError, "CORS_ALLOWED_ORIGINS"):
                validate_production_auth_configuration()

    def test_the_development_stack_sets_a_value(self):
        compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
        self.assertIn("CORS_ALLOWED_ORIGINS: ${CORS_ALLOWED_ORIGINS:-*}", compose)

    def test_the_example_settings_document_the_variable(self):
        example = (Path(__file__).resolve().parents[2] / ".env.example").read_text()
        self.assertIn("# CORS_ALLOWED_ORIGINS=", example)
        self.assertNotIn("No other auth-mode variables are needed", example)

    def test_the_start_up_message_says_what_to_set(self):
        with patch.dict(os.environ, {"AUTH_ENABLED": "true", "CORS_ALLOWED_ORIGINS": ""}):
            with self.assertRaises(RuntimeError) as caught:
                validate_cors_configuration()
        self.assertIn("CORS_ALLOWED_ORIGINS=https://", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
