from __future__ import annotations

from pathlib import Path

from sharp_lab.config import SharpLabConfig
from sharp_lab.downloads import DownloadTaskManager
from sharp_lab.licensing import ModelLicenseService
from sharp_lab.release import CudaRuntimeService, BlenderAddonDownloadService, ReleaseManifest, RuntimeInstallService
from sharp_lab.sharp import SharpIntegrationService, SharpRunRecord


class SharpLabApplication:
    """Application facade shared by CLI and future UI adapters."""

    def __init__(self, config: SharpLabConfig) -> None:
        self.config = config
        self.config.ensure_directories()
        self.release = ReleaseManifest.load(config.base_dir)
        self.runtime_installer = RuntimeInstallService(config.base_dir)
        self.blender_addon_downloader = BlenderAddonDownloadService(config.base_dir)
        self.cuda_runtime = CudaRuntimeService(config.base_dir)
        self.model_license = ModelLicenseService(config.base_dir)
        self.downloads = DownloadTaskManager()
        self.sharp_service = SharpIntegrationService(
            runs_dir=self.config.paths.runs,
            executable=self.config.sharp.executable,
            checkpoint=self.config.sharp.checkpoint,
            default_device=self.config.sharp.default_device,
        )

    def sharp_predict(self, input_path: Path, device: str | None = None) -> SharpRunRecord:
        self.model_license.require_acceptance()
        return self.sharp_service.predict(input_path, device=device)

    def start_sharp_predict(self, input_path: Path, device: str | None = None) -> SharpRunRecord:
        self.model_license.require_acceptance()
        return self.sharp_service.start_predict(input_path, device=device)

    def sharp_runs(self) -> list[SharpRunRecord]:
        return self.sharp_service.list_runs()

    def sharp_run(self, run_id: str) -> SharpRunRecord:
        return self.sharp_service.get_run(run_id)

    def cancel_sharp_run(self, run_id: str) -> SharpRunRecord:
        return self.sharp_service.cancel_run(run_id)

    def sharp_run_log(self, run_id: str, offset: int = 0) -> dict[str, object]:
        return self.sharp_service.read_run_log(run_id, offset=offset)

    def sharp_decimate(
        self,
        run_id: str,
        filename: str,
        ratio: float,
        strategy: str = "importance",
    ) -> tuple[SharpRunRecord, dict[str, object]]:
        run, decimation = self.sharp_service.decimate_run(
            run_id,
            filename=filename,
            ratio=ratio,
            strategy=strategy,
        )
        return run, decimation.to_dict()

    def sharp_transform(
        self,
        run_id: str,
        filename: str,
        rotation_degrees: tuple[float, float, float],
    ) -> tuple[SharpRunRecord, dict[str, object]]:
        run, transform = self.sharp_service.transform_run(
            run_id,
            filename=filename,
            rotation_degrees=rotation_degrees,
        )
        return run, transform.to_dict()

    def sharp_export_format(
        self,
        run_id: str,
        filename: str,
        output_format: str,
    ) -> tuple[SharpRunRecord, dict[str, object]]:
        run, export_record = self.sharp_service.export_run(
            run_id,
            filename=filename,
            output_format=output_format,
        )
        return run, export_record.to_dict()

    def sharp_status(self) -> dict[str, object]:
        return self.sharp_service.installation_status()

    def release_status(self) -> dict[str, object]:
        return self.release.to_dict()

    def blender_addon_status(self) -> dict[str, object]:
        return self.blender_addon_downloader.status(self.release)

    def cuda_status(self) -> dict[str, object]:
        return self.cuda_runtime.status()

    def install_runtime(self) -> Path:
        return self.runtime_installer.install_from_manifest(self.release)

    def start_runtime_install(self) -> dict[str, object]:
        task = self.downloads.start(
            "runtime",
            start_message="Starting runtime installation.",
            worker=lambda reporter: self.runtime_installer.install_from_manifest(
                self.release,
                progress_callback=reporter.download,
                status_callback=reporter.status,
            ),
        )
        return task.to_dict()

    def start_model_download(self) -> dict[str, object]:
        self.model_license.require_acceptance()
        task = self.downloads.start(
            "model",
            start_message="Starting model download.",
            worker=lambda reporter: self.sharp_service.download_default_checkpoint(
                url=self.release.model_url,
                progress_callback=reporter.download,
                expected_sha256=self.release.model_sha256,
            ),
        )
        return task.to_dict()

    def model_license_status(self) -> dict[str, object]:
        return self.model_license.status().to_dict()

    def accept_model_license(self) -> dict[str, object]:
        return self.model_license.accept().to_dict()

    def start_blender_addon_download(self) -> dict[str, object]:
        task = self.downloads.start(
            "blender-addon",
            start_message="Starting Blender add-on download.",
            worker=lambda reporter: self.blender_addon_downloader.download_from_manifest(
                self.release,
                progress_callback=reporter.download,
            ),
        )
        return task.to_dict()

    def start_cuda_enablement(self) -> dict[str, object]:
        task = self.downloads.start(
            "cuda",
            start_message="Starting NVIDIA CUDA enablement.",
            worker=lambda reporter: self.cuda_runtime.enable_cuda(status_callback=reporter.status),
        )
        return task.to_dict()

    def download_status(self, kind: str) -> dict[str, object]:
        return self.downloads.get(kind).to_dict()
