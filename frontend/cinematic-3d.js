import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const stage = document.querySelector('#cinematic-stage');
const viewport = document.querySelector('#three-camera-scene');
let scenePromise;

function requestCameraScene() {
  if (!stage || !viewport || scenePromise) return;
  stage.classList.add('three-loading');
  scenePromise = startCameraScene().catch(error => {
    console.error('Could not load the cinema camera model.', error);
    stage.classList.remove('three-loading');
    const status = stage.querySelector('.stage-footer > span:first-child');
    if (status) status.textContent = 'CAMERA MODEL UNAVAILABLE';
  });
}

window.addEventListener('creatorai:view-change', event => {
  if (event.detail?.view === 'cinematic') requestCameraScene();
});
if (!document.querySelector('#cinematic-studio')?.classList.contains('hidden')) requestCameraScene();

async function startCameraScene() {
  const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, powerPreference: 'low-power' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.3;
  renderer.setClearColor(0x000000, 0);
  renderer.domElement.setAttribute('role', 'presentation');
  viewport.append(renderer.domElement);

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  scene.environmentIntensity = 1.25;
  pmrem.dispose();
  const camera = new THREE.PerspectiveCamera(36, 1, 0.05, 80);
  scene.add(new THREE.HemisphereLight(0xc9d9ea, 0x111721, 2.15));
  const key = new THREE.DirectionalLight(0xf1f6fc, 4.1);
  key.position.set(-3.5, 4.2, 5.5);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0x8ebce7, 2.2);
  fill.position.set(4, 0.5, 2.5);
  scene.add(fill);
  const rim = new THREE.DirectionalLight(0xc0a9ff, 1.35);
  rim.position.set(-1, 2, -4);
  scene.add(rim);

  const gltf = await new GLTFLoader().loadAsync('./assets/cinema-camera.glb');
  const asset = gltf.scene;
  const ground = asset.getObjectByName('ground_0');
  if (ground) ground.removeFromParent();

  const assembly = asset.getObjectByName('body001_low_41');
  if (!assembly) {
    const discovered = [];
    asset.traverse(object => { if (object.name) discovered.push(object.name); });
    throw new Error(`The uploaded camera assembly was not found in the GLB. Imported nodes: ${discovered.slice(0, 35).join(', ')}`);
  }
  asset.updateMatrixWorld(true);

  const parts = assembly.children.filter(child => child.children.length || child.isMesh);
  const lensParts = parts.filter(part => part.name.toLowerCase().startsWith('lenses'));
  const housingParts = parts.filter(part => !part.name.toLowerCase().startsWith('lenses'));
  const wholeBounds = boundsOf(parts);
  const housingBounds = boundsOf(housingParts);
  const lensBounds = boundsOf(lensParts);
  const center = wholeBounds.getCenter(new THREE.Vector3());
  const dimensions = wholeBounds.getSize(new THREE.Vector3());
  const factor = 3.65 / Math.max(dimensions.x, dimensions.y, dimensions.z);

  const lensCenter = lensBounds.getCenter(new THREE.Vector3());
  const housingCenter = housingBounds.getCenter(new THREE.Vector3());
  const forward = lensCenter.sub(housingCenter).normalize();
  if (forward.lengthSq() < 0.5) forward.set(0, 0, 1);

  let right = new THREE.Vector3(1, 0, 0).projectOnPlane(forward).normalize();
  if (right.lengthSq() < 0.5) right.set(0, 0, 1).projectOnPlane(forward).normalize();
  let up = forward.clone().cross(right).normalize();
  if (up.y < -0.25 && Math.abs(forward.y) < 0.85) {
    right.negate();
    up.negate();
  }

  const model = new THREE.Group();
  model.name = 'photoreal-camera-assembly';
  model.scale.setScalar(factor);
  model.position.copy(center).multiplyScalar(-factor);
  model.add(asset);
  scene.add(model);

  const entries = [];
  const parent = assembly;
  parent.updateWorldMatrix(true, false);
  const stableParts = parts.filter(part => part !== assembly);
  const lensIndex = new Map(lensParts.map((part, index) => [part, index]));
  stableParts.forEach((part, index) => {
    const bounds = new THREE.Box3().setFromObject(part);
    const partCenter = bounds.getCenter(new THREE.Vector3());
    const relative = partCenter.clone().sub(housingCenter);
    let offset;

    if (lensIndex.has(part)) {
      const lensNumber = lensIndex.get(part);
      let ringRadial = partCenter.clone().sub(lensCenter).addScaledVector(forward, -partCenter.clone().sub(lensCenter).dot(forward));
      if (ringRadial.lengthSq() < 0.01) {
        const angle = lensNumber * 2.399963229728653;
        ringRadial = right.clone().multiplyScalar(Math.cos(angle)).addScaledVector(up, Math.sin(angle));
      }
      offset = forward.clone().multiplyScalar(0.5 + lensNumber * 0.12).addScaledVector(ringRadial.normalize(), 0.16);
    } else if (/^case_/i.test(part.name)) {
      const side = Math.sign(relative.dot(right)) || (index % 2 ? 1 : -1);
      offset = right.clone().multiplyScalar(side * 1.0).addScaledVector(forward, 0.16);
    } else {
      let radial = relative.addScaledVector(forward, -relative.dot(forward));
      if (radial.lengthSq() < 0.018) {
        const angle = index * 2.399963229728653;
        radial = right.clone().multiplyScalar(Math.cos(angle)).addScaledVector(up, Math.sin(angle));
      }
      const shell = /^body0(0[1-9]|1[0-9]|2[0-5])_/.test(part.name) ? 1.0 : 0.66;
      offset = radial.normalize().multiplyScalar(shell).addScaledVector(forward, ((index % 3) - 1) * 0.13);
    }

    const original = part.position.clone();
    const worldPosition = part.getWorldPosition(new THREE.Vector3());
    const localMoved = parent.worldToLocal(worldPosition.clone().add(offset));
    const localOffset = localMoved.sub(original);
    const phase = lensIndex.has(part) ? 0.06 : 0.13 + (index % 6) * 0.035;
    entries.push({ part, original, offset: localOffset, phase });
  });

  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  function resize() {
    const width = Math.max(1, viewport.clientWidth);
    const height = Math.max(1, viewport.clientHeight);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.up.copy(up);
    camera.fov = width < 560 ? 41 : 36;
    camera.updateProjectionMatrix();
    camera.lookAt(0, 0, 0);
  }
  const observer = new ResizeObserver(resize);
  observer.observe(viewport);
  resize();

  stage.classList.remove('three-loading');
  stage.classList.add('three-ready');
  const status = stage.querySelector('.stage-footer > span:first-child');
  if (status) status.innerHTML = '<i></i> 42 CAMERA COMPONENTS READY';

  let frame;
  const render = () => {
    const rawProgress = getComputedStyle(stage).getPropertyValue('--scroll-progress').trim();
    const progress = reducedMotion.matches ? 1 : THREE.MathUtils.clamp(Number.parseFloat(rawProgress) || 0, 0, 1);
    const assembled = THREE.MathUtils.smoothstep(progress, 0, 1);
    for (const item of entries) {
      const start = item.phase;
      const local = THREE.MathUtils.clamp((assembled - start) / (1 - start), 0, 1);
      const t = local * local * (3 - 2 * local);
      item.part.position.copy(item.original).addScaledVector(item.offset, 1 - t);
    }
    // Keep the assembled camera fully in frame and orbit to a three-quarter view.
    const distance = 6.3 - assembled * 1.05;
    const fov = 40 - assembled * 1.5;
    if (Math.abs(camera.fov - fov) > 0.01) {
      camera.fov = fov;
      camera.updateProjectionMatrix();
    }
    const orbit = 0.18 + assembled * 0.38;
    camera.position.copy(forward).multiplyScalar(distance).addScaledVector(right, distance * orbit).addScaledVector(up, distance * 0.035);
    camera.lookAt(0, 0, 0);
    renderer.render(scene, camera);
    frame = requestAnimationFrame(render);
  };
  render();
  window.addEventListener('pagehide', () => {
    cancelAnimationFrame(frame);
    observer.disconnect();
    renderer.dispose();
  }, { once: true });
}

function boundsOf(objects) {
  const bounds = new THREE.Box3();
  for (const object of objects) bounds.expandByObject(object);
  return bounds;
}
