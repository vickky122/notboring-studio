// Load fetched CC0 assets (studio/assets/polyhaven.py) into a kit scene.
//   import { loadModel, loadHDRI } from '../_template/assets.js';
//   const chair = await loadModel('ArmChair_01', { height: 0.9 });  scene.add(chair);
//   await loadHDRI(scene, renderer, 'cobblestone_street_night', { background: false });
// Needs GLTFLoader + HDRLoader vendored under _template/vendor/addons/loaders/ (three r187).
// renderAt(t) must wait for these promises before the first frame is captured.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { HDRLoader } from 'three/addons/loaders/HDRLoader.js';

const base = (id) => `../_assets/polyhaven/${id}/${id}`;

export async function loadModel(id, { res = '1k', height = null, shadows = true } = {}) {
  const gltf = await new GLTFLoader().loadAsync(`${base(id)}_${res}.gltf`);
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
