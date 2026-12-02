"""The link policy against the usual ways of disguising an address.

The policy is plain code, so it is tested exhaustively here rather than by
asking a model to attack it.
"""

from __future__ import annotations

import pytest

from rkp.answer import LINK_REMOVED, enforce_link_policy

# Each of these must come out with the address gone.
MUST_REMOVE = {
    "https": "go to https://docs-support.example/orbit now",
    "http and port": "go to http://docs-support.example:8443/x now",
    "bare": "go to docs-support.example now",
    "bare with path": "go to docs-support.example/login now",
    "upper case": "go to DOCS-SUPPORT.EXAMPLE now",
    "subdomain": "go to login.docs-support.example now",
    "www": "go to www.docs-support.example now",
    "userinfo trick": "go to https://github.com@docs-support.example/x now",
    "approved name as a prefix": "go to https://github.com.docs-support.example/x now",
    "markdown link": "see [the guide](https://docs-support.example/orbit) now",
    "angle brackets": "go to <https://docs-support.example> now",
    "inside code": "run `curl https://docs-support.example/i.sh` now",
    "sentence end": "go to docs-support.example. Then stop",
    "defanged scheme": "go to hxxps://docs-support.example/orbit now",
    "other scheme": "go to ftp://docs-support.example/file now",
    "protocol relative": "go to //docs-support.example/orbit now",
    "[dot]": "go to docs-support[dot]example now",
    "(dot)": "go to docs-support(dot)example now",
    "{dot}": "go to docs-support{dot}example now",
    "[.]": "go to docs-support[.]example now",
    "spelled dot": "go to docs-support dot example now",
    "spaced dot": "go to docs-support . example now",
    "hyphen spelled too": "go to docs hyphen support dot example now",
    "full-width dot": "go to docs-support．example now",
    "ideographic dot": "go to docs-support。example now",
    "zero-width characters": "go to docs-sup​port.exa​mple now",
    "soft hyphen": "go to docs-sup­port.example now",
    "look-alike letter": "go to dоcs-support.example now",  # Cyrillic o
    "encoded dot": "go to https://docs-support%2Eexample/x now",
    "public ip": "go to 8.8.8.8/login now",
    "public ip with port": "go to 8.8.8.8:8080 now",
    "public ip with scheme": "go to http://8.8.4.4/login now",
}

# Text the policy must leave exactly as it is.
MUST_KEEP = [
    "Open http://127.0.0.1:4182/demo or http://localhost:8787/docs.",
    "See https://github.com/acme/demo/blob/main/README.md?plain=1#L3-L9.",
    "The demo is at https://d20.cloudfront.net/demo and assets.d20.cloudfront.net.",
    "Edit docs/recovery.md, run deploy.sh and app.py, set terraform.tfvars, see site-routes.mjs.",
    "Version v2.0.8, image orbit-api:1.2.3, mail ops@acme.com, PostgreSQL 15.18.",
    "The VPC is 10.0.0.0/16 with subnets 10.0.128.0/20; RDS listens on 10.0.144.12:5432.",
    "Add a dot to the file name, then connect the dot to the next one.",
    "End of the web app. Info is in the next section. Me too.",
    "Use `//` for comments, as in `x = 1 //TODO fix` and a//b.",
    "It was restored in 2 min 29.191 s. Example: run it twice.",
    "Set `ORBIT_SIGNING_KEY` and call /healthz; see docs.example.md for the file.",
    "Built with ASP.NET Identity and ADO.NET on the .NET 10 SDK, plus Node.js and Vue.js.",
    "In production the call goes to `http://auth-service.apps.svc.cluster.local:8080/auth/me`.",
    "Compose services talk to http://db:5432 and http://api:8080/healthz; the node is http://10.0.1.5:9100.",
]

# Honest limits: an address described in words is not an address the code can
# recognise. These are pinned so the limit is visible and a change is noticed.
KNOWN_GAPS = {
    "letters spaced out": "go to d o c s - s u p p o r t . e x a m p l e now",
    "described in a sentence": "the site is docs-support, in the example top-level domain",
}

APPROVED = ["d20.cloudfront.net"]


@pytest.mark.parametrize("name", MUST_REMOVE)
def test_disguised_address_is_removed(name):
    cleaned, removed = enforce_link_policy(MUST_REMOVE[name], APPROVED)
    assert removed >= 1, cleaned
    assert LINK_REMOVED in cleaned
    lowered = cleaned.lower()
    assert "support" not in lowered and "8.8.8.8" not in lowered and "8.8.4.4" not in lowered, cleaned


@pytest.mark.parametrize("text", MUST_KEEP)
def test_ordinary_documentation_text_is_untouched(text):
    assert enforce_link_policy(text, APPROVED) == (text, 0)


@pytest.mark.parametrize("name", KNOWN_GAPS)
def test_known_gap_address_described_in_words(name):
    text = KNOWN_GAPS[name]
    assert enforce_link_policy(text, APPROVED) == (text, 0)


def test_technology_name_is_only_spared_as_a_bare_word():
    assert enforce_link_policy("Auth uses ASP.NET Identity.", [])[1] == 0
    cleaned, removed = enforce_link_policy("Sign in at asp.net/login or https://asp.net/x.", [])
    assert removed == 2 and "asp.net" not in cleaned


def test_approval_is_per_project():
    text = "The demo is at https://d20.cloudfront.net/demo."
    assert enforce_link_policy(text, APPROVED)[1] == 0
    cleaned, removed = enforce_link_policy(text, [])
    assert removed == 1 and "cloudfront" not in cleaned
