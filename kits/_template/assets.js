// Load fetched CC0 assets (studio/assets/polyhaven.py) into a kit scene.
//   import { loadModel, loadHDRI } from '../_template/assets.js';
//   const chair = await loadModel('ArmChair_01', { height: 0.9 });  scene.add(chair);
//   await loadHDRI(scene, renderer, 'cobblestone_street_night', { background: false });
// Needs GLTFLoader + HDRLoader vendored under _template/vendor/addons/loaders/ (three r187).
// renderAt(t) must wait for these promises before the first frame is captured.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { HDRLoader } from 'three/addons/loaders/HDRLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';

// One glTF loader for every kit, with Draco decoding (NASA's GLBs are Draco-compressed). The decoder path is
// resolved against this module, so it works from any kit folder.
const draco = new DRACOLoader().setDecoderPath(new URL('./vendor/addons/libs/draco/gltf/', import.meta.url).href);
const gltfLoader = new GLTFLoader().setDRACOLoader(draco);

const base = (id) => `../_assets/polyhaven/${id}/${id}`;

export async function loadModel(id, { res = '1k', height = null, shadows = true } = {}) {
  const gltf = await gltfLoader.loadAsync(`${base(id)}_${res}.gltf`);
  const obj = gltf.scene;
  obj.traverse((m) => { if (m.isMesh) { m.castShadow = shadows; m.receiveShadow = shadows; } });
  if (height) {                                   // scale to a real-world height in scene units, feet on y=0
    const box = new THREE.Box3().setFromObject(obj);
    obj.scale.multiplyScalar(height / Math.max(1e-6, box.max.y - box.min.y));
    obj.position.y -= new THREE.Box3().setFromObject(obj).min.y;
  }
  return obj;
}

export async function loadHDRI(scene, renderer, id, { res = '1k', background = false, intensity = 1 } = {}) {
  const tex = await new HDRLoader().loadAsync(`${base(id)}_${res}.hdr`);
  tex.mapping = THREE.EquirectangularReflectionMapping;
  const pm = new THREE.PMREMGenerator(renderer);
  const env = pm.fromEquirectangular(tex).texture;
  pm.dispose();
  scene.environment = env;
  scene.environmentIntensity = intensity;
  if (background) { scene.background = tex; scene.backgroundIntensity = intensity; } else tex.dispose();
  return env;
}

// PBR material from an ambientCG texture folder (studio.assets fetch ambientcg textures <id>).
//   floor.material = await loadMaterial('WoodFloor051', { repeat: 4 });
// (ambientCG file naming only; Poly Haven textures use {id}_Diffuse_1k.jpg and are not handled here yet.)
export async function loadMaterial(id, { res = '1K', repeat = 1 } = {}) {
  const dir = `../_assets/ambientcg/${id}/${id}_${res}-JPG_`;
  const tl = new THREE.TextureLoader();
  const load = (map, color = false) => tl.loadAsync(dir + map + '.jpg').then((t) => {
    t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(repeat, repeat);
    if (color) t.colorSpace = THREE.SRGBColorSpace;
    return t;
  }).catch((e) => { if (!color) return null; throw e; });  // optional maps may be missing; the colour map may not
  const [map, normalMap, roughnessMap, aoMap] = await Promise.all(
    [load('Color', true), load('NormalGL'), load('Roughness'), load('AmbientOcclusion')]);
  return new THREE.MeshStandardMaterial({ map, normalMap, roughnessMap, aoMap, roughness: 1 });
}

// Any fetched GLB (NASA, Poly Pizza) by its path under kits/_assets/, scaled to a height. Resolves to null when the
// file is not there (a fresh clone, or the fetch never ran), so a kit can fall back to its own procedural model.
//   const lm = await loadGLB('nasa/apollo-lunar-module/Apollo_Lunar_Module.glb', { height: 2.6 });
export async function loadGLB(rel, { height = null, shadows = true } = {}) {
  const url = `../_assets/${rel}`;
  try {
    const head = await fetch(url, { method: 'HEAD' });
    if (head.status !== 200) return null;          // the runner answers 204 for an asset that is not on disk
  } catch { return null; }
  const gltf = await gltfLoader.loadAsync(url);
  const obj = gltf.scene;
  obj.traverse((m) => { if (m.isMesh) { m.castShadow = shadows; m.receiveShadow = shadows; } });
  if (height) {
    const box = new THREE.Box3().setFromObject(obj);
    obj.scale.multiplyScalar(height / Math.max(1e-6, box.max.y - box.min.y));
    const b2 = new THREE.Box3().setFromObject(obj), c = b2.getCenter(new THREE.Vector3());
    obj.position.x -= c.x; obj.position.z -= c.z; obj.position.y -= b2.min.y;     // centred, feet on y=0
  }
  const pivot = new THREE.Group(); pivot.add(obj);
  return pivot;
}
