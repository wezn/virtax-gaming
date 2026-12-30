import * as THREE from './three.module.js'

const renderer = new THREE.WebGLRenderer({
  canvas: document.querySelector('canvas'),
  antialias: false,
  preserveDrawingBuffer: true,
})
if (!(renderer.getContext() instanceof WebGL2RenderingContext)) throw Error('WebGL 2 required')
renderer.sortObjects = false
const scene = new THREE.Scene()
scene.background = new THREE.Color(0x102030)
const camera = new THREE.OrthographicCamera(-640, 640, 360, -360, 1, 1000)
camera.position.z = 400
const pair = new THREE.Group()
scene.add(pair)
const geometry = new THREE.BoxGeometry(48, 48, 48)
function cube(z, color) {
  const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color }))
  mesh.position.z = z
  pair.add(mesh)
}
// Submit the red cube last. It should be completely hidden by the gold cube
// when the depth buffer is working, even in the game that resumes a return.
cube(0, 0xf0c040)
cube(-100, 0xdb2646)
document.addEventListener('keydown', (event) => {
  if (event.repeat) return
  if (event.key === 'ArrowLeft') pair.position.x -= 64
  if (event.key === 'ArrowRight') pair.position.x += 64
  if (event.key === 'ArrowUp') pair.position.y += 64
  if (event.key === 'ArrowDown') pair.position.y -= 64
  event.preventDefault()
  renderer.render(scene, camera)
})
renderer.render(scene, camera)
