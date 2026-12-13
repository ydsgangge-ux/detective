import * as THREE from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'

export interface SeatSpec {
  id: string
  /** GLB file name under public/table/models, or null for an empty chair. */
  model: string | null
  /** Position around the table in radians; 0 faces the default camera. */
  angle: number
  /** Distance from the table centre; the second ring sits farther out. */
  radius?: number
}

export interface Anchor {
  x: number
  y: number
  visible: boolean
}

export interface TableScene {
  setActive: (seatId: string | null) => void
  dispose: () => void
}

const MODEL_DIR = `${import.meta.env.BASE_URL}table/models/`
const CHAIR_FILE = 'furniture__ChairCushioned.glb'
const CANDELABRUM_FILE = 'medievaldungeon__Candelabrum.glb'
const BARREL_FILE = 'medievaldungeon__Barrel.glb'

const TABLE_RADIUS = 1.0
const TABLE_TOP = 0.75
const SEAT_RADIUS = 1.3
/** Character meshes are ~4.85 units tall; 0.36 brings them to ~1.75 m. */
const CHARACTER_SCALE = 0.36
/** Chair units are already metric (seat top 0.40, back 1.05). */
const CHAIR_SCALE = 0.9
/** Sitting pose keeps the pelvis behind the model origin; push it onto the seat. */
const CHARACTER_FORWARD = 0.2
const HEAD_ANCHOR_Y = 1.56
const EMPTY_ANCHOR_Y = 1.18
/** Fraction of the sitting clip after which the character is already seated. */
const SEATED_FROM = 0.25

interface SeatState {
  id: string
  group: THREE.Group
  anchor: THREE.Object3D
  character: THREE.Object3D | null
  mixer: THREE.AnimationMixer | null
  action: THREE.AnimationAction | null
  head: THREE.Object3D | null
  headBase?: { x: number; y: number }
  nod: boolean
}

export function createTableScene(
  canvas: HTMLCanvasElement,
  seats: SeatSpec[],
  onAnchors: (anchors: Record<string, Anchor>) => void,
  onLoaded?: () => void,
): TableScene {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = 1.15

  const scene = new THREE.Scene()
  scene.background = new THREE.Color('#15100d')
  scene.fog = new THREE.Fog('#15100d', 7, 17)

  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 60)
  const target = new THREE.Vector3(0, 0.78, 0)
  let azimuth = 0
  let elevation = 0.62
  const maxRadius = seats.reduce((value, seat) => Math.max(value, seat.radius ?? SEAT_RADIUS), SEAT_RADIUS)
  let distance = 5.2 + Math.max(0, maxRadius - SEAT_RADIUS) * 1.2

  scene.add(new THREE.HemisphereLight('#ffe7c2', '#2a1c12', 1.25))
  const keyLight = new THREE.DirectionalLight('#ffd8a0', 1.8)
  keyLight.position.set(2.6, 5, 3.2)
  scene.add(keyLight)
  const candleLight = new THREE.PointLight('#ffb45e', 4.2, 7, 1.8)
  candleLight.position.set(0, TABLE_TOP + 0.5, 0)
  scene.add(candleLight)

  const floor = new THREE.Mesh(
    new THREE.CircleGeometry(7, 48),
    new THREE.MeshStandardMaterial({ color: '#2a2019', roughness: 0.96 }),
  )
  floor.rotation.x = -Math.PI / 2
  scene.add(floor)

  const wood = new THREE.MeshStandardMaterial({ color: '#6b472b', roughness: 0.72, metalness: 0.05 })
  const darkWood = new THREE.MeshStandardMaterial({ color: '#3f2a1b', roughness: 0.85 })
  const tableTop = new THREE.Mesh(new THREE.CylinderGeometry(TABLE_RADIUS, TABLE_RADIUS, 0.06, 64), wood)
  tableTop.position.y = TABLE_TOP - 0.03
  scene.add(tableTop)
  const rim = new THREE.Mesh(new THREE.TorusGeometry(TABLE_RADIUS, 0.03, 12, 64), darkWood)
  rim.rotation.x = Math.PI / 2
  rim.position.y = TABLE_TOP - 0.03
  scene.add(rim)
  const leg = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.22, TABLE_TOP - 0.06, 24), darkWood)
  leg.position.y = (TABLE_TOP - 0.06) / 2
  scene.add(leg)
  const base = new THREE.Mesh(new THREE.CylinderGeometry(0.5, 0.56, 0.06, 32), darkWood)
  base.position.y = 0.03
  scene.add(base)

  const ring = new THREE.Mesh(
    new THREE.RingGeometry(0.44, 0.52, 48),
    new THREE.MeshBasicMaterial({ color: '#07c160', transparent: true, opacity: 0.85 }),
  )
  ring.rotation.x = -Math.PI / 2
  ring.position.y = 0.012
  ring.visible = false
  scene.add(ring)

  const states = new Map<string, SeatState>()
  for (const seat of seats) {
    const group = new THREE.Group()
    const radius = seat.radius ?? SEAT_RADIUS
    group.position.set(Math.sin(seat.angle) * radius, 0, Math.cos(seat.angle) * radius)
    group.rotation.y = seat.angle + Math.PI
    const anchor = new THREE.Object3D()
    anchor.position.set(0, seat.model ? HEAD_ANCHOR_Y : EMPTY_ANCHOR_Y, 0)
    group.add(anchor)
    scene.add(group)
    states.set(seat.id, {
      id: seat.id, group, anchor, character: null, mixer: null, action: null, head: null, nod: false,
    })
  }

  const loader = new GLTFLoader()
  const load = (file: string) => loader.loadAsync(MODEL_DIR + file)
  const disposables: { dispose: () => void }[] = []

  const attachCharacter = (state: SeatState, gltf: Awaited<ReturnType<typeof load>>) => {
    const root = gltf.scene
    root.scale.setScalar(CHARACTER_SCALE)
    root.position.set(0, 0, CHARACTER_FORWARD)
    root.traverse((node) => {
      if ((node as THREE.Mesh).isMesh) node.frustumCulled = false
    })
    state.group.add(root)
    state.character = root
    const clip = gltf.animations.find((item) => item.name.endsWith('_Sitting'))
    if (!clip) return
    const mixer = new THREE.AnimationMixer(root)
    const action = mixer.clipAction(clip)
    // 坐下只播一次；播完冻结在坐下的帧，避免反复起坐或停在站姿
    action.setLoop(THREE.LoopOnce, 1)
    action.clampWhenFinished = true
    action.play()
    mixer.addEventListener('finished', () => {
      action.time = clip.duration * SEATED_FROM
      action.paused = true
      mixer.update(0)
    })
    state.mixer = mixer
    state.action = action
    state.head = root.getObjectByName('Head') || null
    state.nod = Boolean(state.head) && clip.tracks.some((track) => track.name === 'Head.quaternion')
    if (state.head) state.headBase = { x: state.head.rotation.x, y: state.head.rotation.y }
  }

  void (async () => {
    const [chair, candelabrum, barrel, ...characters] = await Promise.all([
      load(CHAIR_FILE).catch(() => null),
      load(CANDELABRUM_FILE).catch(() => null),
      load(BARREL_FILE).catch(() => null),
      ...seats.map((seat) => (seat.model ? load(seat.model).catch(() => null) : Promise.resolve(null))),
    ])
    if (chair) {
      chair.scene.traverse((node) => {
        const mesh = node as THREE.Mesh
        if (!mesh.isMesh) return
        disposables.push(mesh.geometry)
        // The CC0 chair ships without textures, so its material renders plain white.
        const material = mesh.material as THREE.MeshStandardMaterial
        if (material?.color) material.color.set('#7a563a')
      })
      for (const state of states.values()) {
        const copy = chair.scene.clone(true)
        copy.scale.setScalar(CHAIR_SCALE)
        // The chair model faces +X; the seat group faces +Z.
        copy.rotation.y = -Math.PI / 2
        state.group.add(copy)
      }
    }
    if (candelabrum) {
      candelabrum.scene.scale.setScalar(0.38)
      candelabrum.scene.position.set(0, TABLE_TOP, 0)
      scene.add(candelabrum.scene)
    }
    if (barrel) {
      const spots: [number, number][] = [[-2.9, -2.4], [2.9, -2.4], [0.8, -3.6]]
      for (const [x, z] of spots) {
        const copy = barrel.scene.clone(true)
        copy.scale.setScalar(0.75)
        copy.position.set(x, 0, z)
        scene.add(copy)
      }
    }
    seats.forEach((seat, index) => {
      const gltf = characters[index]
      const state = states.get(seat.id)
      if (gltf && state) attachCharacter(state, gltf)
    })
    onLoaded?.()
  })()

  let activeId: string | null = null
  let disposed = false

  const applyCamera = () => {
    const flat = Math.cos(elevation) * distance
    camera.position.set(
      target.x + Math.sin(azimuth) * flat,
      target.y + Math.sin(elevation) * distance,
      target.z + Math.cos(azimuth) * flat,
    )
    camera.lookAt(target)
  }

  const resize = () => {
    const parent = canvas.parentElement
    const width = Math.max(parent?.clientWidth || canvas.clientWidth || 1, 1)
    const height = Math.max(parent?.clientHeight || canvas.clientHeight || 1, 1)
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
  }
  resize()
  const observer = new ResizeObserver(resize)
  if (canvas.parentElement) observer.observe(canvas.parentElement)

  let dragging = false
  let lastX = 0
  let lastY = 0
  const onPointerDown = (event: PointerEvent) => {
    dragging = true
    lastX = event.clientX
    lastY = event.clientY
    canvas.setPointerCapture(event.pointerId)
  }
  const onPointerMove = (event: PointerEvent) => {
    if (!dragging) return
    azimuth -= (event.clientX - lastX) * 0.006
    elevation = Math.min(1.15, Math.max(0.22, elevation + (event.clientY - lastY) * 0.004))
    lastX = event.clientX
    lastY = event.clientY
  }
  const onPointerUp = (event: PointerEvent) => {
    dragging = false
    if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId)
  }
  const onWheel = (event: WheelEvent) => {
    event.preventDefault()
    distance = Math.min(8, Math.max(3.4, distance + event.deltaY * 0.003))
  }
  canvas.addEventListener('pointerdown', onPointerDown)
  canvas.addEventListener('pointermove', onPointerMove)
  canvas.addEventListener('pointerup', onPointerUp)
  canvas.addEventListener('pointercancel', onPointerUp)
  canvas.addEventListener('wheel', onWheel, { passive: false })

  const started = performance.now()
  const projected = new THREE.Vector3()
  let frame = 0
  let lastElapsed = 0

  const tick = () => {
    if (disposed) return
    frame = requestAnimationFrame(tick)
    const elapsed = (performance.now() - started) / 1000
    const delta = Math.min(Math.max(elapsed - lastElapsed, 0), 0.1)
    lastElapsed = elapsed

    for (const state of states.values()) {
      const { mixer, head, headBase } = state
      if (!mixer) continue
      mixer.update(delta)
      if (head && headBase) {
        const speaking = state.id === activeId
        head.rotation.x = headBase.x + (speaking ? Math.sin(elapsed * 7) * 0.05 : 0)
        head.rotation.y = headBase.y + (speaking ? Math.sin(elapsed * 2.6) * 0.07 : 0)
      }
    }

    const active = activeId ? states.get(activeId) : undefined
    ring.visible = Boolean(active)
    if (active) {
      ring.position.x = active.group.position.x
      ring.position.z = active.group.position.z
      ring.scale.setScalar(1 + Math.sin(elapsed * 3) * 0.03)
    }

    applyCamera()
    renderer.render(scene, camera)

    const width = renderer.domElement.clientWidth
    const height = renderer.domElement.clientHeight
    const anchors: Record<string, Anchor> = {}
    for (const state of states.values()) {
      state.anchor.getWorldPosition(projected)
      projected.project(camera)
      anchors[state.id] = {
        x: (projected.x * 0.5 + 0.5) * width,
        y: (-projected.y * 0.5 + 0.5) * height,
        visible: projected.z < 1,
      }
    }
    onAnchors(anchors)
  }
  tick()

  return {
    setActive(seatId) {
      activeId = seatId
    },
    dispose() {
      disposed = true
      cancelAnimationFrame(frame)
      observer.disconnect()
      canvas.removeEventListener('pointerdown', onPointerDown)
      canvas.removeEventListener('pointermove', onPointerMove)
      canvas.removeEventListener('pointerup', onPointerUp)
      canvas.removeEventListener('pointercancel', onPointerUp)
      canvas.removeEventListener('wheel', onWheel)
      scene.traverse((node) => {
        const mesh = node as THREE.Mesh
        if (!mesh.isMesh) return
        mesh.geometry?.dispose()
        const material = mesh.material
        if (Array.isArray(material)) material.forEach((item) => item.dispose())
        else material?.dispose()
      })
      disposables.forEach((item) => item.dispose())
      renderer.dispose()
    },
  }
}
