import * as THREE from "three";
import { OrbitControls } from "/assets/vendor/three/OrbitControls.js";
import { SparkRenderer, SplatMesh } from "@sparkjsdev/spark";

const inputPathField = document.getElementById("input-path");
const browseInputButton = document.getElementById("browse-input");
const fileInput = document.getElementById("file-input");
const inputDropZone = document.getElementById("input-drop-zone");
const deviceField = document.getElementById("device");
const runButton = document.getElementById("run-button");
const jumpToRunsButton = document.getElementById("jump-to-runs");
const refreshRunsButton = document.getElementById("refresh-runs");
const refreshRunsTopButton = document.getElementById("runs-refresh-top");
const openLatestRunButton = document.getElementById("open-latest-run");
const runStatus = document.getElementById("run-status");
const processTitle = document.getElementById("process-title");
const processingBadge = document.getElementById("processing-badge");
const processingStateText = document.getElementById("processing-state-text");
const processingElapsed = document.getElementById("processing-elapsed");
const processingDetail = document.getElementById("processing-detail");
const processingSpinner = document.getElementById("processing-spinner");
const progressBar = document.getElementById("progress-bar");
const processingProgress = document.getElementById("processing-progress");
const cancelRunButton = document.getElementById("cancel-run");
const runLog = document.getElementById("run-log");
const workspacePath = document.getElementById("workspace-path");
const sharpStatus = document.getElementById("sharp-status");
const checkpointStatus = document.getElementById("checkpoint-status");
const footerVersion = document.getElementById("footer-version");
const setupBanner = document.getElementById("setup-banner");
const setupTitle = document.getElementById("setup-title");
const setupHint = document.getElementById("setup-hint");
const setupDownloadProgressBar = document.getElementById("setup-download-progress-bar");
const setupDownloadProgressText = document.getElementById("setup-download-progress-text");
const downloadModelButton = document.getElementById("download-model");
const openSetupButton = document.getElementById("open-setup");
const navOpenSetupButton = document.getElementById("nav-open-setup");
const runCount = document.getElementById("run-count");
const latestRunTitle = document.getElementById("latest-run-title");
const latestRunSummary = document.getElementById("latest-run-summary");
const runsList = document.getElementById("runs-list");
const viewerTitle = document.getElementById("viewer-title");
const editorStatus = document.getElementById("editor-status");
const editorRunId = document.getElementById("editor-run-id");
const editorSource = document.getElementById("editor-source");
const editorOutput = document.getElementById("editor-output");
const editorFile = document.getElementById("editor-file");
const canvasWrap = document.getElementById("canvas-wrap");
const refitCameraButton = document.getElementById("refit-camera");
const toggleFlyModeButton = document.getElementById("toggle-fly-mode");
const flyModeHint = document.getElementById("fly-mode-hint");
const flipXButton = document.getElementById("flip-x");
const flipYButton = document.getElementById("flip-y");
const flipZButton = document.getElementById("flip-z");
const turnLeftButton = document.getElementById("turn-left");
const turnRightButton = document.getElementById("turn-right");
const resetPoseButton = document.getElementById("reset-pose");
const artifactSelect = document.getElementById("artifact-select");
const decimationRatio = document.getElementById("decimation-ratio");
const decimationValue = document.getElementById("decimation-value");
const decimateRunButton = document.getElementById("decimate-run");
const downloadPlyButton = document.getElementById("download-ply");
const saveOrientedPlyButton = document.getElementById("save-oriented-ply");
const exportSplatButton = document.getElementById("export-splat");
const copyOutputPathButton = document.getElementById("copy-output-path");
const appShell = document.querySelector(".app-shell");
const runInfoPanel = document.getElementById("run-info-panel");
const toggleRunInfoButton = document.getElementById("toggle-run-info");

const viewButtons = [...document.querySelectorAll("[data-view-target]")];
const viewPanels = [...document.querySelectorAll("[data-view]")];

const scene = new THREE.Scene();
scene.background = new THREE.Color("#141a20");
scene.fog = new THREE.Fog("#141a20", 10, 42);

const renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.setSize(Math.max(canvasWrap.clientWidth, 1), Math.max(canvasWrap.clientHeight, 1));
canvasWrap.appendChild(renderer.domElement);

const camera = new THREE.PerspectiveCamera(55, 1, 0.1, 1000);
camera.position.set(0, 0.8, 4.6);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.07;
controls.target.set(0, 0.2, 0);

const spark = new SparkRenderer({ renderer });
scene.add(spark);

const keyLight = new THREE.DirectionalLight("#fff5da", 1.2);
keyLight.position.set(4, 7, 5);
scene.add(keyLight);

const rimLight = new THREE.DirectionalLight("#87b2ff", 0.55);
rimLight.position.set(-5, 3, -5);
scene.add(rimLight);

const floor = new THREE.Mesh(
  new THREE.CircleGeometry(9, 64),
  new THREE.MeshBasicMaterial({ color: "#20313d", transparent: true, opacity: 0.35, side: THREE.DoubleSide }),
);
floor.rotation.x = -Math.PI / 2;
floor.position.y = -1.6;
scene.add(floor);

let currentSplat = null;
let currentBounds = null;
let currentRotation = new THREE.Euler(0, 0, 0, "XYZ");
let activeRunId = null;
let activeArtifactName = null;
let currentRuns = [];
let currentSharpConfig = null;
let currentAppConfig = null;
let modelDownloadPoller = null;
let processingStartedAt = null;
let processingTimerId = null;
let runPoller = null;
let runPollInFlight = false;
let runLogOffset = 0;
const flyMovement = {
  forward: false,
  backward: false,
  left: false,
  right: false,
  up: false,
  down: false,
  boost: false,
};
const flyClock = new THREE.Clock();
let flyModeEnabled = false;
let flyLookActive = false;
let activePointerId = null;
let lastPointerX = 0;
let lastPointerY = 0;
const flyEuler = new THREE.Euler(0, 0, 0, "YXZ");
const flyForward = new THREE.Vector3();
const flyRight = new THREE.Vector3();
const flyUp = new THREE.Vector3(0, 1, 0);
const boundsSize = new THREE.Vector3();
let runInfoVisible = false;

function formatElapsed(totalSeconds) {
  const minutes = String(Math.floor(totalSeconds / 60)).padStart(2, "0");
  const seconds = String(totalSeconds % 60).padStart(2, "0");
  return `${minutes}:${seconds}`;
}

function getActiveRun() {
  return currentRuns.find((entry) => entry.run_id === activeRunId) ?? null;
}

function getArtifactForRun(run, preferredFilename = activeArtifactName) {
  if (!run?.viewer_urls?.length || !run?.ply_files?.length) {
    return null;
  }

  const requestedIndex = preferredFilename ? run.ply_files.findIndex((name) => name === preferredFilename) : -1;
  const activeIndex = requestedIndex >= 0 ? requestedIndex : 0;
  return {
    filename: run.ply_files[activeIndex],
    url: run.viewer_urls[activeIndex],
  };
}

function updateDecimationValue() {
  decimationValue.textContent = `${decimationRatio.value}%`;
}

function updateProcessingClock() {
  if (!processingStartedAt) {
    processingElapsed.textContent = "00:00";
    return;
  }
  const elapsedSeconds = Math.max(0, Math.floor((Date.now() - processingStartedAt) / 1000));
  processingElapsed.textContent = formatElapsed(elapsedSeconds);
}

function startProcessingClock() {
  if (processingStartedAt) {
    return;
  }
  processingStartedAt = Date.now();
  updateProcessingClock();
  clearInterval(processingTimerId);
  processingTimerId = window.setInterval(updateProcessingClock, 1000);
}

function stopProcessingClock() {
  processingStartedAt = null;
  clearInterval(processingTimerId);
  processingTimerId = null;
  processingElapsed.textContent = "00:00";
}

function setProcessingState(state, message, detail, progress = null, stage = null) {
  processingBadge.classList.remove("is-running", "is-complete", "is-error");
  progressBar.classList.remove("is-indeterminate");
  processingStateText.textContent = state;
  runStatus.textContent = message;
  processingDetail.textContent = detail;
  processTitle.textContent = ["Queued", "Running"].includes(state) ? "Processing in progress" : state === "Complete" ? "Run completed" : state === "Cancelled" ? "Run cancelled" : state === "Error" ? "Run failed" : "Ready to run";

  if (["Queued", "Running"].includes(state)) {
    processingBadge.textContent = state;
    processingBadge.classList.add("is-running");
    processingSpinner.hidden = false;
    cancelRunButton.hidden = false;
    cancelRunButton.disabled = false;
    if (typeof progress === "number") {
      progressBar.style.transform = `scaleX(${Math.max(0, Math.min(100, progress)) / 100})`;
      processingProgress.textContent = `${Math.round(progress)}%`;
    } else {
      progressBar.style.removeProperty("transform");
      progressBar.classList.add("is-indeterminate");
      processingProgress.textContent = stage || "Working";
    }
    startProcessingClock();
    return;
  }

  processingSpinner.hidden = true;
  cancelRunButton.hidden = true;
  if (state === "Complete") {
    processingBadge.textContent = "Complete";
    processingBadge.classList.add("is-complete");
    progressBar.style.transform = "scaleX(1)";
    processingProgress.textContent = "100%";
  } else if (state === "Error") {
    processingBadge.textContent = "Error";
    processingBadge.classList.add("is-error");
    progressBar.style.transform = "scaleX(1)";
    processingProgress.textContent = "Failed";
  } else if (state === "Cancelled") {
    processingBadge.textContent = "Cancelled";
    processingBadge.classList.add("is-error");
    progressBar.style.transform = "scaleX(0)";
    processingProgress.textContent = "Cancelled";
  } else {
    processingBadge.textContent = "Idle";
    progressBar.style.transform = "scaleX(0.18)";
    processingProgress.textContent = "Idle";
  }
  stopProcessingClock();
}

function setBusy(isBusy) {
  runButton.disabled = isBusy;
  openLatestRunButton.disabled = isBusy || !findLatestCompletedRun(currentRuns);
  inputPathField.disabled = isBusy;
  deviceField.disabled = isBusy;
}

function setView(viewName) {
  if (viewName !== "editor" && flyModeEnabled) {
    setFlyMode(false);
  }
  appShell.classList.toggle("is-editor-focus", viewName === "editor");
  for (const button of viewButtons) {
    button.classList.toggle("active", button.dataset.viewTarget === viewName);
  }
  for (const panel of viewPanels) {
    panel.classList.toggle("active", panel.dataset.view === viewName);
  }
  if (viewName === "editor") {
    window.requestAnimationFrame(() => {
      onResize();
      controls.update();
    });
  }
}

function setRunInfoVisible(visible) {
  runInfoVisible = visible;
  runInfoPanel.classList.toggle("is-hidden", !visible);
  toggleRunInfoButton.textContent = visible ? "Hide Info" : "Run Info";
}

function frameBounds(box) {
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const maxDimension = Math.max(size.x, size.y, size.z, 0.5);
  const fitDistance = maxDimension / Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5));

  camera.near = Math.max(0.01, fitDistance / 100);
  camera.far = fitDistance * 100;
  camera.updateProjectionMatrix();

  camera.position.copy(center).add(new THREE.Vector3(maxDimension * 0.08, maxDimension * 0.2, fitDistance * 0.72));
  controls.target.copy(center);
  controls.update();
}

function syncOrbitTarget() {
  const direction = new THREE.Vector3();
  camera.getWorldDirection(direction);
  controls.target.copy(camera.position).add(direction.multiplyScalar(3));
  controls.update();
}

function syncFlyEulerFromCamera() {
  flyEuler.setFromQuaternion(camera.quaternion);
}

function setFlyMode(enabled) {
  flyModeEnabled = enabled;
  controls.enabled = !enabled;
  toggleFlyModeButton.textContent = enabled ? "Exit Fly Mode" : "Enter Fly Mode";
  toggleFlyModeButton.classList.toggle("secondary", !enabled);
  renderer.domElement.classList.toggle("is-fly-mode", enabled);
  flyModeHint.textContent = enabled
    ? "Drag in the viewport to look around. Use `W A S D`, `Q/E`, and `Shift` to move."
    : "Orbit with the mouse, or enter fly mode for drag-to-look navigation.";
  flyClock.getDelta();
  if (enabled) {
    syncFlyEulerFromCamera();
    editorStatus.textContent = "Fly mode enabled. Drag in the viewport to look around.";
    return;
  }

  stopFlyLook();
  for (const key of Object.keys(flyMovement)) {
    flyMovement[key] = false;
  }
  if (!enabled) {
    syncOrbitTarget();
  }
}

function updateFlyMovement() {
  if (!flyModeEnabled) {
    flyClock.getDelta();
    return;
  }

  const delta = Math.min(flyClock.getDelta(), 0.05);
  const sceneScale = currentBounds ? Math.max(1.5, currentBounds.getSize(boundsSize).length() / 5) : 2.5;
  const speed = (flyMovement.boost ? 9 : 3.2) * sceneScale * delta;

  camera.getWorldDirection(flyForward).normalize();
  flyRight.crossVectors(flyForward, flyUp).normalize();

  if (flyMovement.forward) {
    camera.position.addScaledVector(flyForward, speed);
  }
  if (flyMovement.backward) {
    camera.position.addScaledVector(flyForward, -speed);
  }
  if (flyMovement.left) {
    camera.position.addScaledVector(flyRight, -speed);
  }
  if (flyMovement.right) {
    camera.position.addScaledVector(flyRight, speed);
  }
  if (flyMovement.up) {
    camera.position.addScaledVector(flyUp, speed);
  }
  if (flyMovement.down) {
    camera.position.addScaledVector(flyUp, -speed);
  }
}

function onMovementKey(event, pressed) {
  if (!flyModeEnabled) {
    return;
  }

  switch (event.code) {
    case "KeyW":
      flyMovement.forward = pressed;
      break;
    case "KeyS":
      flyMovement.backward = pressed;
      break;
    case "KeyA":
      flyMovement.left = pressed;
      break;
    case "KeyD":
      flyMovement.right = pressed;
      break;
    case "KeyE":
      flyMovement.up = pressed;
      break;
    case "KeyQ":
      flyMovement.down = pressed;
      break;
    case "ShiftLeft":
    case "ShiftRight":
      flyMovement.boost = pressed;
      break;
    default:
      return;
  }

  event.preventDefault();
}

function stopFlyLook() {
  flyLookActive = false;
  activePointerId = null;
  renderer.domElement.classList.remove("is-fly-looking");
}

function startFlyLook(event) {
  if (!flyModeEnabled || event.button !== 0) {
    return;
  }

  flyLookActive = true;
  activePointerId = event.pointerId;
  lastPointerX = event.clientX;
  lastPointerY = event.clientY;
  renderer.domElement.classList.add("is-fly-looking");
  if (renderer.domElement.setPointerCapture) {
    renderer.domElement.setPointerCapture(event.pointerId);
  }
  event.preventDefault();
}

function updateFlyLook(event) {
  if (!flyModeEnabled || !flyLookActive || event.pointerId !== activePointerId) {
    return;
  }

  const deltaX = event.movementX || event.clientX - lastPointerX;
  const deltaY = event.movementY || event.clientY - lastPointerY;
  lastPointerX = event.clientX;
  lastPointerY = event.clientY;

  syncFlyEulerFromCamera();
  flyEuler.y -= deltaX * 0.003;
  flyEuler.x -= deltaY * 0.0022;
  flyEuler.x = THREE.MathUtils.clamp(flyEuler.x, -Math.PI / 2 + 0.05, Math.PI / 2 - 0.05);
  camera.quaternion.setFromEuler(flyEuler);
}

function endFlyLook(event) {
  if (event.pointerId !== activePointerId) {
    return;
  }
  if (renderer.domElement.releasePointerCapture) {
    renderer.domElement.releasePointerCapture(event.pointerId);
  }
  stopFlyLook();
}

function applyCurrentRotation() {
  if (!currentSplat) {
    return;
  }
  currentSplat.rotation.copy(currentRotation);
}

function rotateCurrent(axis, radians) {
  if (!currentSplat) {
    editorStatus.textContent = "Open a run in the editor first.";
    return;
  }
  currentRotation[axis] += radians;
  applyCurrentRotation();
  editorStatus.textContent = `Adjusted orientation on ${axis.toUpperCase()}.`;
}

function resetPose() {
  if (!currentSplat) {
    editorStatus.textContent = "Open a run in the editor first.";
    return;
  }
  currentRotation.set(0, 0, 0);
  applyCurrentRotation();
  if (currentBounds) {
    frameBounds(currentBounds);
  }
  editorStatus.textContent = "Reset orientation.";
}

async function mountSplat(url, title) {
  if (currentSplat) {
    scene.remove(currentSplat);
    currentSplat.dispose();
    currentSplat = null;
    currentBounds = null;
  }

  const splat = new SplatMesh({ url });
  currentRotation.set(0, 0, 0);
  currentSplat = splat;
  scene.add(splat);
  await splat.initialized;

  currentBounds = splat.getBoundingBox(false);
  frameBounds(currentBounds);
  viewerTitle.textContent = title;
  editorStatus.textContent = "Splat loaded.";
}

function findLatestCompletedRun(runs) {
  return runs.find((run) => run.viewer_urls?.length);
}

function formatRunSummary(run) {
  if (!run) {
    return "No runs yet.";
  }
  return `${run.status} on ${run.device} in ${run.duration_seconds}s`;
}

function updateLatestRun(run) {
  runCount.textContent = String(currentRuns.length);
  if (!run) {
    latestRunTitle.textContent = "No run yet";
    latestRunSummary.textContent = "Your latest run will appear here with a shortcut into the editor.";
    openLatestRunButton.disabled = true;
    return;
  }

  latestRunTitle.textContent = run.run_id;
  latestRunSummary.textContent = `${formatRunSummary(run)}${run.error ? ` · ${run.error}` : ""}`;
  openLatestRunButton.disabled = !run.viewer_urls?.length;
}

function describeSetup(sharp, release) {
  if (!sharp.executable_exists) {
    const canInstallRuntime = Boolean(release?.can_download_runtime);
    return {
      runtime: "missing runtime",
      checkpoint: "waiting for runtime",
      title: canInstallRuntime ? "This build still needs the SHARP runtime" : "No local SHARP runtime was found",
      hint: canInstallRuntime
        ? "Open Setup to install the SHARP runtime into Sharp Lab’s writable local data folder before running predictions."
        : "This workspace does not include a bundled SHARP runtime. Add runtime/run-sharp here, point sharp_lab.toml at an existing SHARP install, or use a packaged build that already bundles the runtime.",
      canDownload: false,
      quiet: false,
    };
  }

  if (sharp.checkpoint_mode === "download-required") {
    return {
      runtime: "ready",
      checkpoint: "download required",
      title: "The runtime is present, but the Apple model is not downloaded yet",
      hint: `Download the Apple SHARP model into ${sharp.preferred_checkpoint} before running predictions.`,
      canDownload: Boolean(sharp.can_download_checkpoint),
      quiet: true,
    };
  }

  if (sharp.checkpoint_mode === "download-available" || sharp.checkpoint_mode === "auto-download") {
    return {
      runtime: "ready",
      checkpoint: "download available",
      title: "Local setup is ready",
      hint: `The studio can run now. You can still download the Apple model into ${sharp.preferred_checkpoint} if you want to avoid a first-run fetch later.`,
      canDownload: Boolean(sharp.can_download_checkpoint),
      quiet: true,
    };
  }

  if (sharp.checkpoint_mode === "configured-missing") {
    return {
      runtime: "ready",
      checkpoint: "configured path missing",
      title: "The runtime is present, but the checkpoint path is broken",
      hint: "Update the checkpoint path in sharp_lab.json or bundle the model into runtime/models before shipping this app.",
      canDownload: Boolean(sharp.can_download_checkpoint),
      quiet: false,
    };
  }

  return {
    runtime: "ready",
    checkpoint: "bundled",
    title: "Setup complete",
    hint: "Everything needed for local runs is already installed on this machine.",
    canDownload: false,
    quiet: true,
  };
}

function updateEditorMeta(run) {
  if (!run) {
    activeArtifactName = null;
    viewerTitle.textContent = "No splat loaded";
    editorRunId.textContent = "-";
    editorSource.textContent = "-";
    editorOutput.textContent = "-";
    editorFile.textContent = "-";
    editorStatus.textContent = "Choose a completed run from the Runs page to start editing.";
    artifactSelect.innerHTML = '<option value="">No output yet</option>';
    artifactSelect.disabled = true;
    decimateRunButton.disabled = true;
    downloadPlyButton.disabled = true;
    saveOrientedPlyButton.disabled = true;
    exportSplatButton.disabled = true;
    copyOutputPathButton.disabled = true;
    return;
  }

  editorRunId.textContent = run.run_id;
  editorSource.textContent = run.input_path;
  editorOutput.textContent = run.output_dir;
  const activeArtifact = getArtifactForRun(run);
  activeArtifactName = activeArtifact?.filename || null;
  editorFile.textContent = activeArtifact?.filename || "-";
  artifactSelect.innerHTML = "";
  if (run.ply_files?.length) {
    for (const filename of run.ply_files) {
      const option = document.createElement("option");
      option.value = filename;
      option.textContent = filename;
      artifactSelect.appendChild(option);
    }
    artifactSelect.value = activeArtifact?.filename || run.ply_files[0];
    artifactSelect.disabled = false;
  } else {
    artifactSelect.innerHTML = '<option value="">No output yet</option>';
    artifactSelect.disabled = true;
  }
  decimateRunButton.disabled = !run.viewer_urls?.length;
  downloadPlyButton.disabled = !activeArtifact;
  saveOrientedPlyButton.disabled = !activeArtifact;
  exportSplatButton.disabled = !activeArtifact;
  copyOutputPathButton.disabled = false;
}

function renderRuns(runs) {
  runsList.innerHTML = "";

  if (!runs.length) {
    runsList.innerHTML = '<p class="hint">No local SHARP runs yet.</p>';
    return;
  }

  for (const run of runs) {
    const item = document.createElement("article");
    item.className = `run-item${run.run_id === activeRunId ? " active" : ""}`;

    const title = document.createElement("h3");
    title.className = "run-title";
    title.textContent = run.run_id;
    item.appendChild(title);

    const meta = document.createElement("p");
    meta.className = "run-meta";
    meta.textContent = `${run.status} · ${run.device} · ${run.duration_seconds}s`;
    item.appendChild(meta);

    const source = document.createElement("p");
    source.className = "run-meta";
    source.textContent = run.input_path;
    item.appendChild(source);

    if (run.error) {
      const error = document.createElement("p");
      error.className = "run-error";
      error.textContent = run.error;
      item.appendChild(error);
    }

    const actions = document.createElement("div");
    actions.className = "run-actions";

    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "secondary";
    openButton.textContent = run.viewer_urls?.length ? "Open Editor" : "No Output";
    openButton.disabled = !run.viewer_urls?.length;
    openButton.addEventListener("click", async () => {
      await openRunInEditor(run.run_id);
    });
    actions.appendChild(openButton);

    const copyLogButton = document.createElement("button");
    copyLogButton.type = "button";
    copyLogButton.className = "secondary";
    copyLogButton.textContent = "Copy Log Path";
    copyLogButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(run.log_path);
        setView("runs");
        editorStatus.textContent = `Copied log path for ${run.run_id}.`;
      } catch (error) {
        console.error(error);
      }
    });
    actions.appendChild(copyLogButton);

    if (["queued", "running"].includes(run.status)) {
      const cancelButton = document.createElement("button");
      cancelButton.type = "button";
      cancelButton.className = "secondary";
      cancelButton.textContent = "Cancel";
      cancelButton.addEventListener("click", async () => {
        await cancelRun(run.run_id);
      });
      actions.appendChild(cancelButton);
    }

    item.appendChild(actions);
    runsList.appendChild(item);
  }
}

function formatDownloadBytes(value) {
  if (value == null) {
    return "";
  }
  if (value < 1024) {
    return `${value} B`;
  }
  const units = ["KB", "MB", "GB"];
  let size = value / 1024;
  let unit = units[0];
  for (const nextUnit of units) {
    unit = nextUnit;
    if (size < 1024 || nextUnit === units[units.length - 1]) {
      break;
    }
    size /= 1024;
  }
  return `${size.toFixed(size >= 100 ? 0 : 1)} ${unit}`;
}

function renderSetupDownloadTask(task) {
  setupDownloadProgressBar.classList.remove("is-indeterminate");

  if (!task || task.status === "idle") {
    setupDownloadProgressBar.style.transform = "scaleX(0)";
    setupDownloadProgressText.textContent = "No model download in progress.";
    return;
  }

  if (task.status === "running") {
    if (task.percent != null) {
      setupDownloadProgressBar.style.transform = `scaleX(${task.percent / 100})`;
      setupDownloadProgressText.textContent = task.total_bytes != null
        ? `${task.percent}% · ${formatDownloadBytes(task.bytes_downloaded)} / ${formatDownloadBytes(task.total_bytes)}`
        : task.detail
          ? `${task.percent}% · ${task.message} ${task.detail}`
          : `${task.percent}% · ${task.message}`;
      return;
    }

    setupDownloadProgressBar.style.transform = "scaleX(1)";
    setupDownloadProgressBar.classList.add("is-indeterminate");
    setupDownloadProgressText.textContent = task.bytes_downloaded
      ? `${formatDownloadBytes(task.bytes_downloaded)} downloaded`
      : "Starting download...";
    return;
  }

  setupDownloadProgressBar.style.transform = task.status === "completed" ? "scaleX(1)" : "scaleX(0)";
  setupDownloadProgressText.textContent = task.status === "completed"
    ? (task.total_bytes ? `${formatDownloadBytes(task.total_bytes)} downloaded` : "Download completed.")
    : (task.error || task.message || "Download failed.");
}

async function fetchModelDownloadTask() {
  const response = await fetch("/api/setup/downloads/model");
  if (!response.ok) {
    throw new Error("Could not load model download progress.");
  }
  const payload = await response.json();
  renderSetupDownloadTask(payload.task);
  return payload.task;
}

function stopModelDownloadPolling() {
  if (modelDownloadPoller) {
    window.clearInterval(modelDownloadPoller);
    modelDownloadPoller = null;
  }
}

function startModelDownloadPolling() {
  stopModelDownloadPolling();
  downloadModelButton.disabled = true;
  const runner = async () => {
    try {
      const task = await fetchModelDownloadTask();
      if (task.status !== "running") {
        stopModelDownloadPolling();
        await fetchConfig();
        if (task.status === "completed") {
          setProcessingState(
            "Idle",
            "Apple SHARP model downloaded.",
            `Saved the checkpoint to ${task.result_path}. You can now run predictions without waiting for the first-run model fetch.`,
          );
          setupTitle.textContent = "Apple SHARP model ready";
          setupHint.textContent = `Saved the checkpoint to ${task.result_path}.`;
        } else if (task.status === "failed") {
          setupTitle.textContent = "Could not download the Apple SHARP model";
          setupHint.textContent = task.error || task.message;
          setProcessingState("Error", task.error || task.message, "Check your internet connection and try the model download again.");
        }
      } else {
        setupTitle.textContent = "Downloading the Apple SHARP model";
        setupHint.textContent = task.detail || task.message;
      }
    } catch (error) {
      console.error(error);
      stopModelDownloadPolling();
    }
  };

  runner();
  modelDownloadPoller = window.setInterval(runner, 700);
}

async function fetchConfig() {
  const response = await fetch("/api/config");
  if (!response.ok) {
    throw new Error("Could not load config.");
  }
  const payload = await response.json();
  currentAppConfig = payload;
  currentSharpConfig = payload.sharp;
  const setup = describeSetup(payload.sharp, payload.release);
  workspacePath.textContent = payload.workspace;
  sharpStatus.textContent = setup.runtime;
  checkpointStatus.textContent = setup.checkpoint;
  footerVersion.textContent = payload.release?.release_version || "local";
  setupTitle.textContent = setup.title;
  setupHint.textContent = setup.hint;
  setupBanner.classList.toggle("is-quiet", setup.quiet);
  downloadModelButton.hidden = !setup.canDownload || payload.sharp.checkpoint_exists;
  downloadModelButton.disabled = !setup.canDownload || payload.sharp.checkpoint_exists;
  downloadModelButton.textContent = "Download Apple Model";
}

async function downloadModel() {
  if (!currentAppConfig?.model_license?.accepted) {
    setProcessingState(
      "Error",
      "Review the Apple model license before downloading.",
      "Open System Setup, accept the non-commercial research license, then return to the Studio.",
    );
    openSetup();
    return;
  }
  downloadModelButton.disabled = true;
  downloadModelButton.textContent = "Downloading...";
  setupTitle.textContent = "Downloading the Apple SHARP model";
  setupHint.textContent = currentSharpConfig?.preferred_checkpoint
    ? `Saving the checkpoint to ${currentSharpConfig.preferred_checkpoint}.`
    : "Saving the checkpoint into the local runtime folder.";

  try {
    const response = await fetch("/api/setup/download-checkpoint", {
      method: "POST",
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not download the Apple SHARP model.");
    }
    renderSetupDownloadTask(payload.task);
    startModelDownloadPolling();
  } catch (error) {
    console.error(error);
    setupTitle.textContent = "Could not download the Apple SHARP model";
    setupHint.textContent = error.message;
    setProcessingState("Error", error.message, "Check your internet connection and try the model download again.");
  }
}

function openSetup() {
  const path = currentAppConfig?.release?.setup_path || "/setup";
  window.location.href = path;
}

async function fetchRuns() {
  const response = await fetch("/api/runs");
  if (!response.ok) {
    throw new Error("Could not load runs.");
  }
  const payload = await response.json();
  currentRuns = payload.runs;
  renderRuns(currentRuns);
  updateLatestRun(currentRuns[0] ?? null);
  updateEditorMeta(getActiveRun());
  return currentRuns;
}

function stopRunPolling() {
  if (runPoller) {
    window.clearInterval(runPoller);
    runPoller = null;
  }
}

async function fetchRunLog(runId) {
  const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/log?offset=${runLogOffset}`);
  if (!response.ok) {
    throw new Error("Could not read the live SHARP log.");
  }
  const payload = await response.json();
  if (payload.log.text) {
    if (runLogOffset === 0) {
      runLog.textContent = "";
    }
    runLog.textContent += payload.log.text;
    runLog.scrollTop = runLog.scrollHeight;
  }
  runLogOffset = payload.log.next_offset;
}

function renderActiveRun(run) {
  const state = run.status === "queued" ? "Queued" : "Running";
  const stage = (run.stage || run.status).replaceAll("-", " ");
  setProcessingState(
    state,
    run.status === "queued" ? `Run ${run.run_id} is queued.` : `Running ${run.run_id}.`,
    `Device: ${run.device}. Current stage: ${stage}. Live output is shown below.`,
    run.progress,
    stage,
  );
}

async function pollActiveRun(runId) {
  if (runPollInFlight) {
    return;
  }
  runPollInFlight = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not refresh the active run.");
    }
    const run = payload.run;
    currentRuns = currentRuns.some((entry) => entry.run_id === run.run_id)
      ? currentRuns.map((entry) => entry.run_id === run.run_id ? run : entry)
      : [run, ...currentRuns];
    renderRuns(currentRuns);
    await fetchRunLog(runId);

    if (["queued", "running"].includes(run.status)) {
      renderActiveRun(run);
      return;
    }

    stopRunPolling();
    setBusy(false);
    await fetchRuns();
    if (run.status === "completed") {
      updateLatestRun(run);
      setProcessingState("Complete", `Created run ${run.run_id}.`, "Open the completed run in the Editor to inspect and export it.", 100);
    } else if (run.status === "cancelled") {
      setProcessingState("Cancelled", "The SHARP run was cancelled.", "Its partial log remains available in Run history.");
    } else {
      setProcessingState("Error", run.error || "SHARP run failed.", "Review the live log or the saved run log for details.");
    }
  } catch (error) {
    console.error(error);
    stopRunPolling();
    setBusy(false);
    setProcessingState("Error", error.message, "The run may still exist in Run history; refresh to inspect its state.");
  } finally {
    runPollInFlight = false;
  }
}

function startRunPolling(run) {
  stopRunPolling();
  activeRunId = run.run_id;
  runLogOffset = 0;
  runLog.textContent = "Waiting for SHARP output...";
  setBusy(true);
  renderActiveRun(run);
  runPoller = window.setInterval(() => pollActiveRun(run.run_id), 700);
  pollActiveRun(run.run_id);
}

async function cancelRun(runId = activeRunId) {
  if (!runId) {
    return;
  }
  cancelRunButton.disabled = true;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not cancel the run.");
    }
    setProcessingState("Running", "Cancellation requested.", "Waiting for the SHARP process to stop.", null, "cancelling");
  } catch (error) {
    console.error(error);
    cancelRunButton.disabled = false;
    setProcessingState("Error", error.message, "The run is still active unless Run history reports otherwise.");
  }
}

async function uploadInputFile(file) {
  if (!file) {
    return;
  }
  setProcessingState("Running", `Importing ${file.name}...`, "Copying the selected image into the local Sharp Lab workspace.", null, "uploading");
  setBusy(true);
  try {
    const response = await fetch(`/api/inputs?filename=${encodeURIComponent(file.name)}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not import the selected image.");
    }
    inputPathField.value = payload.input.path;
    setProcessingState("Idle", `${file.name} is ready.`, "Choose a device or keep Auto, then start the SHARP run.");
  } catch (error) {
    console.error(error);
    setProcessingState("Error", error.message, "Choose another image or paste a local path.");
  } finally {
    setBusy(false);
    fileInput.value = "";
  }
}

async function createRun() {
  const inputPath = inputPathField.value.trim();
  if (!inputPath) {
    setProcessingState("Error", "Enter an input image or folder path first.", "The run cannot start until an input path is provided.");
    return;
  }

  setView("process");
  setBusy(true);
  setProcessingState("Queued", "Preparing the SHARP run.", "The job will start as soon as the local runtime is available.", 0, "queued");

  try {
    const response = await fetch("/api/predict", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ input_path: inputPath, device: deviceField.value || null }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "SHARP run failed.");
    }

    const run = payload.run;
    currentRuns = [run, ...currentRuns.filter((entry) => entry.run_id !== run.run_id)];
    renderRuns(currentRuns);
    startRunPolling(run);
  } catch (error) {
    console.error(error);
    setProcessingState("Error", error.message, "Check the run log path in the Runs page if SHARP failed before producing output.");
    setBusy(false);
  }
}

async function openRunInEditor(runId, preferredFilename = null) {
  const run = currentRuns.find((entry) => entry.run_id === runId);
  if (!run) {
    return;
  }

  activeRunId = run.run_id;
  activeArtifactName = preferredFilename;
  updateEditorMeta(run);
  renderRuns(currentRuns);
  setView("editor");

  const artifact = getArtifactForRun(run);
  if (!artifact) {
    editorStatus.textContent = "This run has no viewable output.";
    return;
  }

  try {
    editorStatus.textContent = "Loading splat...";
    activeArtifactName = artifact.filename;
    editorFile.textContent = artifact.filename;
    artifactSelect.value = artifact.filename;
    await mountSplat(artifact.url, artifact.filename);
    syncOrbitTarget();
  } catch (error) {
    console.error(error);
    editorStatus.textContent = "Failed to load the selected splat.";
  }
}

function downloadCurrentPly() {
  const run = getActiveRun();
  const artifact = getArtifactForRun(run);
  if (!artifact) {
    editorStatus.textContent = "No exported `.ply` is available for this run.";
    return;
  }

  const link = document.createElement("a");
  link.href = artifact.url;
  link.download = artifact.filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  editorStatus.textContent = "Started download for the current `.ply`.";
}

async function saveOrientedCopy() {
  const run = getActiveRun();
  const artifact = getArtifactForRun(run);
  if (!run || !artifact) {
    editorStatus.textContent = "Open a run with a PLY output first.";
    return;
  }

  const rotationDegrees = [currentRotation.x, currentRotation.y, currentRotation.z]
    .map((value) => THREE.MathUtils.radToDeg(value));
  saveOrientedPlyButton.disabled = true;
  editorStatus.textContent = `Saving the current orientation into a new copy of ${artifact.filename}...`;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/transform`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: artifact.filename,
        rotation_degrees: rotationDegrees,
      }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not save the oriented PLY.");
    }
    currentRuns = currentRuns.map((entry) => entry.run_id === run.run_id ? payload.run : entry);
    renderRuns(currentRuns);
    await openRunInEditor(run.run_id, payload.transform.output_file);
    editorStatus.textContent = `Saved ${payload.transform.output_file}; its orientation is now part of the PLY data.`;
  } catch (error) {
    console.error(error);
    editorStatus.textContent = error.message;
  } finally {
    saveOrientedPlyButton.disabled = !getArtifactForRun(getActiveRun());
  }
}

async function exportCurrentSplat() {
  const run = getActiveRun();
  const artifact = getArtifactForRun(run);
  if (!run || !artifact) {
    editorStatus.textContent = "Open a Gaussian PLY first.";
    return;
  }
  exportSplatButton.disabled = true;
  editorStatus.textContent = `Converting ${artifact.filename} to the portable .splat format...`;
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: artifact.filename, format: "splat" }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not export .splat.");
    }
    currentRuns = currentRuns.map((entry) => entry.run_id === run.run_id ? payload.run : entry);
    const link = document.createElement("a");
    link.href = payload.export.url;
    link.download = payload.export.output_file;
    document.body.appendChild(link);
    link.click();
    link.remove();
    editorStatus.textContent = `Exported ${payload.export.output_file} with ${payload.export.gaussians} Gaussians.`;
  } catch (error) {
    console.error(error);
    editorStatus.textContent = error.message;
  } finally {
    exportSplatButton.disabled = !getArtifactForRun(getActiveRun());
  }
}

async function copyOutputPath() {
  const run = getActiveRun();
  if (!run) {
    editorStatus.textContent = "Open a run first.";
    return;
  }
  try {
    await navigator.clipboard.writeText(run.output_dir);
    editorStatus.textContent = `Copied output path for ${run.run_id}.`;
  } catch (error) {
    console.error(error);
    editorStatus.textContent = "Could not copy the output path.";
  }
}

async function decimateCurrentRun() {
  const run = getActiveRun();
  const artifact = getArtifactForRun(run);
  if (!run || !artifact) {
    editorStatus.textContent = "Open a run with a `.ply` output first.";
    return;
  }

  decimateRunButton.disabled = true;
  editorStatus.textContent = `Creating decimated copy from ${artifact.filename}...`;

  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(run.run_id)}/decimate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: artifact.filename,
        ratio: Number(decimationRatio.value) / 100,
      }),
    });
    const payload = await response.json();
    if (!response.ok) {
      throw new Error(payload.error || "Could not decimate the selected PLY.");
    }

    currentRuns = currentRuns.map((entry) => entry.run_id === run.run_id ? payload.run : entry);
    renderRuns(currentRuns);
    updateLatestRun(currentRuns[0] ?? null);
    await openRunInEditor(run.run_id, payload.decimation.output_file);
    editorStatus.textContent = `Created ${payload.decimation.output_file} with ${payload.decimation.decimated_vertices} vertices.`;
  } catch (error) {
    console.error(error);
    editorStatus.textContent = error.message;
  } finally {
    const activeRun = getActiveRun();
    decimateRunButton.disabled = !activeRun?.viewer_urls?.length;
  }
}

function onResize() {
  const width = Math.max(canvasWrap.clientWidth, 1);
  const height = Math.max(canvasWrap.clientHeight, 1);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
  renderer.setSize(width, height);
}

function animate() {
  updateFlyMovement();
  if (!flyModeEnabled) {
    controls.update();
  }
  renderer.render(scene, camera);
}

runButton.addEventListener("click", createRun);
cancelRunButton.addEventListener("click", () => cancelRun());
browseInputButton.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", () => uploadInputFile(fileInput.files?.[0]));
inputDropZone.addEventListener("dragover", (event) => {
  event.preventDefault();
  inputDropZone.classList.add("is-dragging");
});
inputDropZone.addEventListener("dragleave", () => inputDropZone.classList.remove("is-dragging"));
inputDropZone.addEventListener("drop", (event) => {
  event.preventDefault();
  inputDropZone.classList.remove("is-dragging");
  uploadInputFile(event.dataTransfer?.files?.[0]);
});
jumpToRunsButton.addEventListener("click", () => setView("runs"));
refreshRunsButton.addEventListener("click", async () => {
  try {
    await fetchRuns();
    const activeRun = currentRuns.find((run) => ["queued", "running"].includes(run.status));
    if (activeRun) {
      startRunPolling(activeRun);
    } else {
      setBusy(false);
      setProcessingState("Idle", "Runs refreshed.", "Browse your history or start another SHARP run.");
    }
  } catch (error) {
    console.error(error);
    setProcessingState("Error", error.message, "The app could not refresh the local run history.");
  }
});
refreshRunsTopButton.addEventListener("click", async () => {
  try {
    await fetchRuns();
  } catch (error) {
    console.error(error);
  }
});
openLatestRunButton.addEventListener("click", async () => {
  const latestRun = findLatestCompletedRun(currentRuns);
  if (latestRun) {
    await openRunInEditor(latestRun.run_id);
  }
});
refitCameraButton.addEventListener("click", () => {
  if (currentBounds) {
    frameBounds(currentBounds);
    editorStatus.textContent = "Refit camera.";
  }
});
toggleFlyModeButton.addEventListener("click", () => {
  if (!activeRunId) {
    editorStatus.textContent = "Open a run in the editor first.";
    return;
  }
  setFlyMode(!flyModeEnabled);
});
flipXButton.addEventListener("click", () => rotateCurrent("x", Math.PI));
flipYButton.addEventListener("click", () => rotateCurrent("y", Math.PI));
flipZButton.addEventListener("click", () => rotateCurrent("z", Math.PI));
turnLeftButton.addEventListener("click", () => rotateCurrent("y", Math.PI / 2));
turnRightButton.addEventListener("click", () => rotateCurrent("y", -Math.PI / 2));
resetPoseButton.addEventListener("click", resetPose);
downloadPlyButton.addEventListener("click", downloadCurrentPly);
saveOrientedPlyButton.addEventListener("click", saveOrientedCopy);
exportSplatButton.addEventListener("click", exportCurrentSplat);
copyOutputPathButton.addEventListener("click", copyOutputPath);
artifactSelect.addEventListener("change", async () => {
  const run = getActiveRun();
  if (!run) {
    return;
  }
  await openRunInEditor(run.run_id, artifactSelect.value);
});
decimationRatio.addEventListener("input", updateDecimationValue);
decimateRunButton.addEventListener("click", decimateCurrentRun);
downloadModelButton.addEventListener("click", downloadModel);
openSetupButton.addEventListener("click", openSetup);
navOpenSetupButton.addEventListener("click", openSetup);

for (const button of viewButtons) {
  button.addEventListener("click", () => setView(button.dataset.viewTarget));
}

toggleRunInfoButton.addEventListener("click", () => {
  setRunInfoVisible(!runInfoVisible);
});
renderer.domElement.addEventListener("pointerdown", startFlyLook);
renderer.domElement.addEventListener("pointermove", updateFlyLook);
renderer.domElement.addEventListener("pointerup", endFlyLook);
renderer.domElement.addEventListener("pointercancel", endFlyLook);
renderer.domElement.addEventListener("pointerleave", endFlyLook);
window.addEventListener("keydown", (event) => onMovementKey(event, true));
window.addEventListener("keyup", (event) => onMovementKey(event, false));
window.addEventListener("blur", stopFlyLook);
window.addEventListener("resize", onResize);
renderer.setAnimationLoop(animate);
updateEditorMeta(null);
updateDecimationValue();
setRunInfoVisible(false);
setProcessingState("Idle", "Enter a path and start a SHARP run.", "The app will keep this page focused on processing until the run completes.");
onResize();

(async function bootstrap() {
  try {
    await fetchConfig();
    const modelTask = await fetchModelDownloadTask();
    if (modelTask.status === "running") {
      startModelDownloadPolling();
    }
    await fetchRuns();
    const activeRun = currentRuns.find((run) => ["queued", "running"].includes(run.status));
    if (activeRun) {
      startRunPolling(activeRun);
    } else {
      setBusy(false);
    }
  } catch (error) {
    console.error(error);
    setProcessingState("Error", error.message, "The local UI could not load its initial configuration.");
  }
})();
