from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path


MODEL_LICENSE_NAME = "Apple Machine Learning Research Model License"
MODEL_LICENSE_URL = (
    "https://github.com/apple/ml-sharp/blob/"
    "1eaa046834b81852261262b41b0919f5c1efdd2e/LICENSE_MODEL"
)
MODEL_LICENSE_VERSION = "apple-ml-sharp-1eaa046834b81852261262b41b0919f5c1efdd2e"
MODEL_LICENSE_SUMMARY = (
    "The Apple SHARP model is licensed for non-commercial research use. "
    "It is not licensed for product or commercial service development."
)
ACCEPTANCE_FILE = "model-license-acceptance.json"


@dataclass(frozen=True)
class ModelLicenseStatus:
    accepted: bool
    accepted_at: str | None
    name: str = MODEL_LICENSE_NAME
    url: str = MODEL_LICENSE_URL
    version: str = MODEL_LICENSE_VERSION
    summary: str = MODEL_LICENSE_SUMMARY

    def to_dict(self) -> dict[str, object]:
        return {
            "accepted": self.accepted,
            "accepted_at": self.accepted_at,
            "name": self.name,
            "url": self.url,
            "version": self.version,
            "summary": self.summary,
        }


class ModelLicenseService:
    def __init__(self, base_dir: Path) -> None:
        self.acceptance_path = base_dir.resolve() / ACCEPTANCE_FILE

    def status(self) -> ModelLicenseStatus:
        try:
            payload = json.loads(self.acceptance_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ModelLicenseStatus(accepted=False, accepted_at=None)

        accepted = bool(
            payload.get("accepted") is True
            and payload.get("license_version") == MODEL_LICENSE_VERSION
        )
        accepted_at = str(payload.get("accepted_at")) if accepted else None
        return ModelLicenseStatus(accepted=accepted, accepted_at=accepted_at)

    def accept(self) -> ModelLicenseStatus:
        self.acceptance_path.parent.mkdir(parents=True, exist_ok=True)
        accepted_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "accepted": True,
            "accepted_at": accepted_at,
            "license_name": MODEL_LICENSE_NAME,
            "license_url": MODEL_LICENSE_URL,
            "license_version": MODEL_LICENSE_VERSION,
        }
        temporary_path = self.acceptance_path.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary_path.replace(self.acceptance_path)
        return self.status()

    def require_acceptance(self) -> None:
        if not self.status().accepted:
            raise RuntimeError(
                "Review and accept the Apple SHARP model license in System Setup before using or downloading the model."
            )
