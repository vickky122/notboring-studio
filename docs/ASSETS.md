# Free assets: search and fetch instead of hand-building every prop

Kits can use real 3D models, real-world lighting (HDRIs), PBR textures and stock video, fetched from free
sources by one CLI. Files land in `kits/_assets/<source>/<id>/` (git-ignored); every download is recorded with
its licence and credit in `kits/_assets/MANIFEST.json` (committed).

| Source | What | Licence | Key |
|---|---|---|---|
| [Poly Haven](https://polyhaven.com) | realistic models, HDRIs, textures | CC0 | none |
| [ambientCG](https://ambientcg.com) | PBR materials, HDRIs | CC0 | none |
| [Poly Pizza](https://poly.pizza) | low-poly models | CC0 / CC-BY only (NC, ND refused) | `POLYPIZZA_API_KEY` |
| [Pexels](https://www.pexels.com) | stock video | Pexels License | `PEXELS_API_KEY` |
| [Pixabay](https://pixabay.com) | stock video | Pixabay Content License | `PIXABAY_API_KEY` |

```bash
python -m studio.assets sources
python -m studio.assets search "office chair"                  # keyless 3D sources
python -m studio.assets search "night street" --kind hdris
python -m studio.assets search "rain window" --kind video      # needs a video key
python -m studio.assets fetch polyhaven models sofa_02 --res 1k
python -m studio.assets fetch ambientcg textures WoodFloor051
python -m studio.assets credits                                 # credit lines for captions / README
```

![asset_demo: CC0 sofa, table, plant, lamp and wood floor, lit by a real night HDRI](img/asset_demo.jpg)

In a kit (`kits/_template/assets.js`, GLTFLoader + HDRLoader vendored from three r187):

```js
import { loadModel, loadHDRI, loadMaterial } from '../_template/assets.js';
await loadHDRI(scene, renderer, 'cobblestone_street_night', { intensity: 0.6 });   // real lighting + reflections
const sofa = await loadModel('sofa_02', { height: 0.85 });                          // scaled to real height
floor.material = await loadMaterial('WoodFloor051', { repeat: 5 });
```

Await every load before resolving `window.ready`, so no frame renders half-loaded. Working example:
`kits/asset_demo` (`node studio/render/three_runner.mjs kits/asset_demo kits/asset_demo/demo_shots.json <out> --fps 1`).

Rules: keys come from the environment only, never hard-coded. Do not use a stock clip that shows a
recognisable real person as if they were part of our story. 3D assets: Powered by Poly Haven; textures from ambientCG.com (CC0).
