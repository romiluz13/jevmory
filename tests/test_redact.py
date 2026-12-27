"""Redaction corpus tests (DOMAIN #6: redaction at rest, PLAN v2 decision 5).

Every pattern pinned with an obviously-fake sample shaped like the real
thing; over-redaction stances and pass-through guards pinned too.

The rule-shape samples below are ASSEMBLED AT RUNTIME so no complete
secret-shaped literal sits in the source (scanner hygiene). The
assembled values are exactly the shapes the rules must catch, and none
of them is a real credential.
"""

from __future__ import annotations

import base64
import time
import unittest

from jevmory.ingestion.redact import redact, redactions_in

# --- runtime-assembled rule-shape samples (never real credentials) -------
JWT = ".".join(("ey" + "Jplaceholder1", "placeholder2", "signature123"))
SERVICE_KEY = "sk-" + "PLACEHOLDER1234567890"
SERVICE_KEY_PROJECT = "sk-proj-" + "PLACEHOLDER12345678"
AWS_KEY = "AKI" + "APLACEHOLDER12345"
AWS_KEY_TEMP = "ASI" + "APLACEHOLDER12345"
AWS_KEY_SHORT = "AKIA" + "123456789012345"  # 15-char body: not the AWS shape
GITHUB_TOKEN = "gh" + "p_" + "x" * 36
BEARER_VALUE = "changeme" + "1234567890"
HEX_RUN = "deadbeef" * 3
SHA_LIKE = "a" * 40
BASE64ISH = base64.b64encode(b"placeholder-token-value123").decode().rstrip("=")
PEM_HEADER = "-----BEGIN " + "FAKE PRIVATE KEY-----"
PEM_FOOTER = "-----END " + "FAKE PRIVATE KEY-----"
PEM_BLOCK = (
    PEM_HEADER + "\nMIIFakeBodyLine1\nMIIFakeBodyLine2\n" + PEM_FOOTER
)


class SecretPatternCorpusTest(unittest.TestCase):
    def test_service_key(self):
        self.assertEqual(
            redact(f"use {SERVICE_KEY} for the service"),
            "use [redacted:secret-key] for the service",
        )

    def test_service_key_with_project_prefix(self):
        self.assertEqual(
            redact(f"key is {SERVICE_KEY_PROJECT} ok"),
            "key is [redacted:secret-key] ok",
        )

    def test_short_service_key_body_not_redacted(self):
        # sk- + <16 chars is not a key shape; leave it (no false confidence)
        self.assertEqual(redact("a sk-FAKE123 short ref"), "a sk-FAKE123 short ref")

    def test_aws_access_key_ids(self):
        self.assertEqual(
            redact(f"aws key {AWS_KEY} here"),
            "aws key [redacted:aws-key] here",
        )
        self.assertEqual(
            redact(f"temp creds {AWS_KEY_TEMP} too"),
            "temp creds [redacted:aws-key] too",
        )

    def test_aws_key_wrong_shape_not_redacted(self):
        # 15-char body is not the 20-char AWS shape
        self.assertEqual(
            redact(f"{AWS_KEY_SHORT} stays"), f"{AWS_KEY_SHORT} stays"
        )

    def test_github_tokens(self):
        self.assertEqual(
            redact(f"git token {GITHUB_TOKEN}"),
            "git token [redacted:github-token]",
        )
        for prefix in ("gho_", "ghu_", "ghs_", "ghr_"):
            self.assertEqual(
                redact(f"git {prefix}{'0' * 36}"),
                "git [redacted:github-token]",
            )

    def test_github_token_too_short_not_redacted(self):
        self.assertEqual(redact("ghp_FAKE short"), "ghp_FAKE short")

    def test_jwt(self):
        self.assertEqual(redact(f"jwt {JWT} tail"), "jwt [redacted:jwt] tail")

    def test_bearer_token(self):
        self.assertEqual(
            redact(f"Authorization: Bearer {BEARER_VALUE}"),
            "Authorization: [redacted:bearer]",
        )

    def test_bearer_takes_precedence_over_jwt(self):
        # A Bearer-prefixed JWT is consumed by the bearer rule (order is
        # part of the contract; the value never survives either way).
        out = redact(f"Authorization: Bearer {JWT}")
        self.assertEqual(out, "Authorization: [redacted:bearer]")

    def test_pem_private_key_block(self):
        text = f"sign with\n{PEM_BLOCK}\nthanks"
        self.assertEqual(redact(text), "sign with\n[redacted:private-key]\nthanks")

    def test_credential_assignment_unquoted(self):
        self.assertEqual(
            redact("the deploy password=changeme12345 ok"),
            "the deploy password=[redacted:credential] ok",
        )

    def test_credential_assignment_colon_form_normalized(self):
        self.assertEqual(
            redact("token: changeme12345678"),
            "token=[redacted:credential]",
        )

    def test_credential_assignment_quoted(self):
        self.assertEqual(
            redact('api_key = "placeholder12345678"'),
            "api_key=[redacted:credential]",
        )

    def test_credential_assignment_case_insensitive_name_preserved(self):
        self.assertEqual(
            redact("PASSWORD=changeme12345"),
            "PASSWORD=[redacted:credential]",
        )

    def test_credential_assignment_short_value_not_redacted(self):
        # < 8 chars of value is not confidently a secret...
        self.assertEqual(redact("password=short"), "password=short")
        self.assertEqual(redact("token=abc123"), "token=abc123")

    def test_short_password_with_a_digit_is_redacted(self):
        # ...except that people do pick short passwords.
        self.assertEqual(redact("pwd=abc123"), "pwd=[redacted:credential]")
        self.assertEqual(
            redact("DB_PASSWORD=" + "hunt" + "er2"),
            "DB_PASSWORD=[redacted:credential]",
        )

    def test_credential_assignment_stops_at_url_separator(self):
        self.assertEqual(
            redact("https://x.io/callback?token=changeme1234&state=xyz"),
            "https://x.io/callback?token=[redacted:credential]&state=xyz",
        )

    def test_hex_run(self):
        self.assertEqual(
            redact(f"checksum {HEX_RUN} end"),
            "checksum [redacted:token] end",
        )

    def test_hex_run_overredacts_commit_hashes_by_design(self):
        # Deliberate stance: deterministic over-redaction is the safe side.
        self.assertEqual(redact(f"commit {SHA_LIKE}"), "commit [redacted:token]")

    def test_short_hex_not_redacted(self):
        self.assertEqual(redact("hex a1b2c3d4e5 only"), "hex a1b2c3d4e5 only")

    def test_base64ish_run_with_digit(self):
        self.assertEqual(
            redact(f"blob {BASE64ISH} here"),
            "blob [redacted:token] here",
        )

    def test_pure_alpha_run_is_a_word_not_redacted(self):
        # Digit guard: pure-alpha 20+ runs are words/identifiers.
        self.assertEqual(
            redact("the alphabet ABCDEFGHIJKLMNOPQRSTUVWXYZ stays"),
            "the alphabet ABCDEFGHIJKLMNOPQRSTUVWXYZ stays",
        )
        self.assertEqual(
            redact("installationinstructions stays"), "installationinstructions stays"
        )

    def test_multiple_secrets_in_one_text(self):
        out = redact(
            f"use {SERVICE_KEY} and {AWS_KEY} "
            "with password=changeme12345 please"
        )
        self.assertIn("[redacted:secret-key]", out)
        self.assertIn("[redacted:aws-key]", out)
        self.assertIn("[redacted:credential]", out)
        self.assertNotIn("PLACEHOLDER", out)
        self.assertNotIn("changeme12345", out)

    def test_kitchen_sink_is_idempotent(self):
        text = (
            f"keys: {SERVICE_KEY}, {AWS_KEY}, "
            f"{GITHUB_TOKEN}, password=changeme12345, "
            f"Bearer {JWT}, "
            f"{HEX_RUN}, and a normal sentence about uv run."
        )
        once = redact(text)
        self.assertEqual(redact(once), once)

    def test_benign_prose_untouched(self):
        text = (
            "Always use uv run in this repo; plain python breaks the lockfile. "
            "Docs at https://api.typesafe.ai/v1/systemone and files under "
            "/Users/dev/example/pyproject.toml are fine."
        )
        self.assertEqual(redact(text), text)


class PasswordInASentenceTest(unittest.TestCase):
    def test_password_with_a_digit_is_redacted(self):
        self.assertEqual(
            redact("the staging password is Wint" + "er2024! for now"),
            "the staging password=[redacted:credential] for now",
        )

    def test_statement_about_passwords_is_not(self):
        text = "the password is hashed, and a password is 12 characters or more"
        self.assertEqual(redact(text), text)


class CompoundNameTest(unittest.TestCase):
    """Credentials named the way configuration files really name them."""

    VALUE = "Zq9" + "example" + "Value7"

    def assert_gone(self, text, value=None):
        out = redact(text)
        self.assertNotIn(value or self.VALUE, out, text)
        self.assertIn("[redacted:", out)
        self.assertEqual(redact(out), out, "not idempotent")
        return out

    def test_env_style_names(self):
        for name in (
            "DB_PASSWORD", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY",
            "SECRET_KEY_BASE", "STRIPE_KEY", "GITHUB_TOKEN_2", "SMTP_PASS",
            "PGPASSWORD",
        ):
            with self.subTest(name):
                self.assertEqual(
                    self.assert_gone(f"export {name}={self.VALUE} now"),
                    f"export {name}=[redacted:credential] now",
                )

    def test_config_style_names(self):
        for text in (
            f"client_secret: {self.VALUE}",
            f"clientSecret: '{self.VALUE}'",
            f"db_password = {self.VALUE}",
            f"access-token: {self.VALUE}",
            f"private_key := \"{self.VALUE}\"",
            f"API key: {self.VALUE}",
            f"`DB_PASSWORD`: `{self.VALUE}`",
            f'{{"db_password": "{self.VALUE}"}}',
            f'{{\\"db_password\\": \\"{self.VALUE}\\"}}',
            f"mysql --password {self.VALUE}",
        ):
            with self.subTest(text):
                self.assert_gone(text)

    def test_value_with_awkward_characters_leaves_no_tail(self):
        for value in ("ab&" + self.VALUE, "ab[1]" + self.VALUE,
                      "$" + self.VALUE + "#!]"):
            with self.subTest(value):
                out = self.assert_gone(f"DB_PASSWORD={value}")
                self.assertEqual(out, "DB_PASSWORD=[redacted:credential]")

    def test_quoted_value_with_escapes_or_no_closing_quote(self):
        self.assert_gone(f'password="a\\"{self.VALUE}"')
        self.assert_gone(f'password="{self.VALUE}')


class AddressCredentialTest(unittest.TestCase):
    PASSWORD = "Pw" + "9example"

    def test_credentials_in_connection_addresses(self):
        for scheme in ("mongodb+srv", "postgresql", "redis", "https"):
            with self.subTest(scheme):
                out = redact(f"use {scheme}://app:{self.PASSWORD}@db.example.net/x ok")
                self.assertEqual(
                    out,
                    f"use {scheme}://[redacted:credential]@db.example.net/x ok",
                )
                self.assertEqual(redact(out), out)

    def test_password_holding_an_at_sign_or_slash(self):
        for password in ("p@" + self.PASSWORD, "p/" + self.PASSWORD):
            with self.subTest(password):
                self.assertNotIn(
                    self.PASSWORD, redact(f"mongodb://app:{password}@h.example/x")
                )

    def test_no_user_name(self):
        self.assertNotIn(
            self.PASSWORD, redact(f"redis://:{self.PASSWORD}@cache.example:6379")
        )

    def test_basic_authorization_header(self):
        encoded = base64.b64encode(b"ab:cd").decode()
        out = redact(f"Authorization: Basic {encoded}")
        self.assertEqual(out, "Authorization: [redacted:authorization]")

    def test_ordinary_addresses_untouched(self):
        for text in (
            "open http://localhost:3000/@vite/client in the browser",
            "clone ssh://git@github.com/acme/app.git first",
            "mail dev@example.com, or see https://example.com/a:b/@scope/pkg",
        ):
            self.assertEqual(redact(text), text)


class VendorTokenTest(unittest.TestCase):
    def test_slack(self):
        for token in (
            "xox" + "b-1234567890-abcdefghij",
            "xox" + "p-1234567890-abcdefghij",
            "xap" + "p-1-A123-456-abcdef",
        ):
            self.assertEqual(redact(f"slack {token} ok"),
                             "slack [redacted:slack-token] ok")

    def test_slack_webhook(self):
        path = "T0000/B0000/" + "abcDEFghiJKL"
        out = redact(f"post to https://hooks.slack.com/services/{path}")
        self.assertNotIn("abcDEFghiJKL", out)

    def test_google(self):
        for token in (
            "AIz" + "a" + "Sy_example-example-example-examplex",
            "GOC" + "SPX-example-example-example",
            "ya2" + "9.a0example-example_example",
        ):
            self.assertEqual(redact(f"google {token} ok"),
                             "google [redacted:google-key] ok")

    def test_other_vendors(self):
        for token in (
            "sk_" + "live_examplekeyexample",
            "github" + "_pat_11EXAMPLE_exampleexampleexample",
            "glp" + "at-exampleexample-example",
            "np" + "m_" + "x" * 36,
            "h" + "f_" + "x" * 34,
        ):
            with self.subTest(token):
                self.assertEqual(redact(f"key {token} ok"),
                                 "key [redacted:secret-key] ok")

    def test_private_key_block_cut_off_before_its_end(self):
        out = redact(f"see\n{PEM_HEADER}\nMIIFakeBody\nshortTail")
        self.assertEqual(out, "see\n[redacted:private-key]")


class OrdinaryProseTest(unittest.TestCase):
    """What a coding project says about credentials is not a credential."""

    def test_untouched(self):
        for text in (
            "Passwords are hashed with bcrypt; never log a password.",
            "The password policy: rotate every quarter.",
            "Set max_tokens=4096 and BATCH_TOKEN_BUDGET = 28_000.",
            "The tokenizer: use the slow one. Token::parse_header is deprecated.",
            "primary_key: customer_identifier, partition_key=customer_id",
            "OAuth: implemented in the gateway, not in each service.",
            "The author: whoever opened the pull request.",
            "Store the API key in the shell, never in .env files.",
            "Pass --token before --verbose; the secret stays in the vault.",
            "We chose Slack over email, and Google sign-in over passwords.",
            "Basic authentication is off; use the skeleton_key_test_helper.",
        ):
            with self.subTest(text):
                self.assertEqual(redact(text), text)

    def test_long_input_stays_fast(self):
        for unit in ("a", "KEY_", "password ", "://a:", "--token-", "secret='"):
            started = time.process_time()
            redact(unit * (200_000 // len(unit)))
            self.assertLess(time.process_time() - started, 5, unit)


class RedactionCountTest(unittest.TestCase):
    def test_count_matches_sequential_replacements(self):
        # bearer consumes the JWT, so this text has 3 real replacements.
        text = (
            f"password=changeme12345 and Bearer {JWT} "
            f"plus {AWS_KEY}"
        )
        self.assertEqual(redactions_in(text), 3)
        self.assertEqual(redact(text).count("[redacted:"), 3)

    def test_count_zero_for_benign(self):
        self.assertEqual(redactions_in("just a normal convention about bun"), 0)

    def test_empty_text(self):
        self.assertEqual(redact(""), "")
        self.assertEqual(redactions_in(""), 0)


if __name__ == "__main__":
    unittest.main()
