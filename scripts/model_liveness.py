"""Weekly model-liveness check (ADR-013 model-pinning policy).

Makes one tiny Messages API call with the pinned ``NLP_MODEL_ID`` and exits non-zero,
with a readable reason, if the model no longer answers (retired, renamed or
misconfigured). Run from the repository root:

    python scripts/model_liveness.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from apps.api.core.config import settings  # noqa: E402


def main() -> int:
    model = settings.nlp_model_id
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)
    try:
        response = client.messages.create(
            model=model,
            max_tokens=256,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": "Reply with the single word: ok"}],
        )
    except anthropic.NotFoundError:
        print(f"::error::Model {model} was not found: it is retired or the ID is wrong. "
              "Pick a current model, update NLP_MODEL_ID and CLAUDE.md (ADR-013).")
        return 1
    except anthropic.AuthenticationError:
        print("::error::ANTHROPIC_API_KEY was rejected.")
        return 1
    except anthropic.APIStatusError as exc:
        print(f"::error::Model {model} returned HTTP {exc.status_code}: {exc.message}")
        return 1
    except anthropic.APIConnectionError as exc:
        print(f"::error::Could not reach the Claude API: {exc}")
        return 1

    print(f"Model {response.model} answered (stop_reason={response.stop_reason}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
