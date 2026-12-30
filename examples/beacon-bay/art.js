// Paint the coastline once. Only the dials, lit connections and lamps can
// change, so the inactive water and sky stay completely still between turns.
function seaChart(canvas) {
  const tau = 2 * Math.PI
  const cream = '#fff4d6'
  const ink = '#071932'
  const gold = '#ffc556'
  const mint = '#73f4de'
  let c = canvas.getContext('2d', { alpha: false })
  let seed = 315
  function random() {
    seed = (1664525 * seed + 1013904223) >>> 0
    return seed / 4294967296
  }
  function layer(w, h, paint) {
    const image = document.createElement('canvas')
    image.width = w
    image.height = h
    const previous = c
    c = image.getContext('2d')
    paint()
    c = previous
    return image
  }
  function gradient(y1, y2, ...colors) {
    const g = c.createLinearGradient(0, y1, 0, y2)
    colors.forEach((color, i) => g.addColorStop(i / (colors.length - 1), color))
    return g
  }
  function fill(x, y, w, h, color) {
    c.fillStyle = color
    c.fillRect(x, y, w, h)
  }
  function dot(x, y, r, color, ry = r) {
    c.beginPath()
    c.ellipse(x, y, r, ry, 0, 0, tau)
    c.fillStyle = color
    c.fill()
  }
  function stroke(color, width) {
    c.lineCap = 'round'
    c.lineJoin = 'round'
    c.lineWidth = width
    c.strokeStyle = color
    c.stroke()
  }
  function line(color, width, ...points) {
    c.beginPath()
    for (let i = 0; i < points.length; i += 2) c.lineTo(points[i], points[i + 1])
    stroke(color, width)
  }
  function poly(color, ...points) {
    c.beginPath()
    for (let i = 0; i < points.length; i += 2) c.lineTo(points[i], points[i + 1])
    c.closePath()
    c.fillStyle = color
    c.fill()
  }
  function ring(x, y, radius, color, width, start = 0, end = tau) {
    c.beginPath()
    c.arc(x, y, radius, start, end)
    stroke(color, width)
  }
  function halo(x, y, r, color) {
    const g = c.createRadialGradient(x, y, 0, x, y, r)
    g.addColorStop(0, color)
    g.addColorStop(1, color.slice(0, 7) + '00')
    fill(x - r, y - r, 2 * r, 2 * r, g)
  }
  function label(text, x, y, size, color = cream, align = 'center') {
    c.font = 'bold ' + size + 'px "DejaVu Sans", sans-serif'
    c.textAlign = align
    c.fillStyle = color
    c.fillText(text, x, y)
  }
  function sparkle(x, y, r, color) {
    const q = r * 0.23
    poly(
      color,
      x,
      y - r,
      x + q,
      y - q,
      x + r,
      y,
      x + q,
      y + q,
      x,
      y + r,
      x - q,
      y + q,
      x - r,
      y,
      x - q,
      y - q,
    )
  }
  function waves() {
    const surface = gradient(114, 720, '#397c98', '#164b6b', '#143959', '#102945', '#0a1d37')
    fill(0, 114, 1280, 606, surface)
    for (let i = 0; i < 2100; i++) {
      const x = random() * 1290
      const y = 117 + random() * 600
      const w = 2 + random() * (y * 0.045)
      line(random() > 0.55 ? '#65e2de1c' : '#05153730', 0.6 + random() * 2, x, y, x + w, y)
    }
    for (let i = 0; i < 190; i++) {
      const depth = random() ** 2
      const x = 818 + (random() - 0.5) * (58 + depth * 200)
      const y = 116 + depth * 265
      line('#ffc88b45', 1 + random() * 2.8, x, y, x + random() * 32, y)
    }
    for (let i = 0; i < 52; i++)
      sparkle(1280 * random(), 121 + 596 * random(), 1 + random() * 5, '#d2fffa8c')
  }
  function landscape() {
    fill(0, 0, 1280, 117, gradient(0, 122, '#0b183c', '#253669', '#945f88', '#ffc092'))
    halo(822, 88, 106, '#ff9775aa')
    dot(822, 89, 37, gradient(52, 127, '#fff4b9', '#ffab74'))
    for (let i = 0; i < 130; i++) {
      const x = random() * 1280
      const y = random() * 79
      if (x > 416 && x < 971) dot(x, y, random() + 0.3, '#fff5c4ab')
    }
    for (const [x, y] of [
      [692, 28],
      [914, 43],
      [485, 31],
      [601, 16],
      [761, 55],
    ])
      sparkle(x, y, 3.4, cream)
    for (const [x, y, w] of [
      [720, 84, 86],
      [834, 98, 100],
      [900, 78, 114],
      [496, 87, 76],
    ]) {
      dot(x, y, w, 2.1, '#ffccae97')
      dot(x + 12, y - 5, w * 0.52, 1.3, '#ffccae93')
    }
    for (const [x, y, r] of [
      [743, 65, 9],
      [766, 52, 6],
      [778, 69, 5],
    ]) {
      c.beginPath()
      c.moveTo(x - r, y - 3)
      c.quadraticCurveTo(x - 2, y - 3, x, y + 2)
      c.quadraticCurveTo(x + 3, y - 4, x + r, y - 5)
      stroke('#293249', 2)
    }
    for (let j = 0; j < 2; j++) {
      const points = [0, 119]
      for (let x = 0; x <= 1320; x += 24) {
        const a = Math.min(1, Math.abs(818 - x) / 225)
        points.push(x, 116 - a * (9 + random() * 14 + 15 * (1 + Math.sin(x / 59 + j * 5))) + j * 9)
      }
      poly(j ? '#162844' : '#39416d', ...points, 1320, 119)
    }
    for (let i = 0; i < 43; i++) {
      const x = random() * 1280
      if (Math.abs(x - 820) < 165) continue
      const y = 107 + random() * 7
      fill(x, y - 6, 7, 10, '#142b4a')
      poly('#142b4a', x - 2, y - 6, x + 3, y - 12, x + 9, y - 6)
      fill(x + 1, y - 3, 2, 2, '#ffbe70')
    }
    waves()
    // Leave an opening around the setting sun.
    const sky = c.createLinearGradient(0, 0, 1280, 0)
    sky.addColorStop(0, '#081d40eb')
    sky.addColorStop(0.44, '#11254beb')
    sky.addColorStop(0.6, '#14295000')
    sky.addColorStop(0.68, '#14295000')
    sky.addColorStop(0.78, '#142950eb')
    sky.addColorStop(1, '#081d40e6')
    fill(0, 0, 1280, 114, sky)
    sideCliffs()
    label('Beacon Bay', 42, 55, 46, cream, 'left')
    sparkle(387, 36, 14, gold)
    sparkle(407, 23, 6, gold)
  }
  function sideCliffs() {
    for (let side = 0; side < 2; side++) {
      c.save()
      if (side) {
        c.translate(1280, 0)
        c.scale(-1, 1)
      }
      for (const [x, y, span] of [
        [-38, 175, 212],
        [-80, 535, 117],
        [-20, 740, 268],
      ]) {
        const h = y === 740 ? 109 : 58
        dot(x, y, span + 3, '#61cdc4', h * 0.22)
        poly(
          '#071d35',
          0,
          y - h,
          x + span * 0.54,
          y - h * 0.82,
          x + span * 0.85,
          y - h * 0.45,
          x + span,
          y,
          0,
          y + 13,
        )
        for (let k = 0; k < 10; k++) {
          const xx = span * random() * 0.72
          const yy = y - h * (0.72 - (xx / span) * 0.6)
          const r = (16 + random() * 44) * (y === 175 ? 0.52 : 1)
          for (let i = 0; i < 3; i++) {
            const tip = yy - r + i * r * 0.27
            const w = (i + 2) * r * 0.076
            poly(i === 2 ? '#081728' : '#103044', xx, tip, xx + w, tip + r * 0.55, xx - w, tip + r * 0.55)
          }
        }
      }
      c.restore()
    }
  }
  function island(x, y, radius) {
    dot(x, y + 9, radius + 9, '#64e4cd42', 22)
    dot(x, y + 7, radius + 3, '#89ecdc', 18)
    dot(x, y + 5, radius, '#081a32', 18)
    for (let i = 0; i < 12; i++) {
      const xx = x + ((i - 5.5) * radius) / 6
      const h = (0.45 + random() * 0.6) * (1 - Math.abs(i - 5.5) * 0.08) * radius * 0.58
      const w = 11 + random() * 9
      poly('#14243b', xx - w, y, xx - 7, y - h, xx + 6, y - h * 1.14, xx + w, y - 3, xx + 6, y + 9)
      poly('#285364', xx - w, y, xx - 7, y - h, xx + 1, y - h, xx - 5, y - 8)
      poly('#379984', xx - w, y - h * 0.78, xx - 7, y - h, xx + 5, y - h * 1.14, xx + 9, y - h * 0.94)
      if (i % 3 === 1) {
        dot(xx - 7, y - h - 2, 7, '#19515a')
        dot(xx + 1, y - h - 6, 8, '#25756b')
        dot(xx + 6, y - h - 3, 6, '#479985')
      }
    }
    for (let i = 0; i < 6; i++) {
      const xx = x + (random() - 0.5) * radius * 1.8
      const yy = y + 27 + random() * 21
      line('#8efbe980', 2, xx, yy, xx + random() * 19, yy)
    }
  }
  function bridge(a, b, active) {
    const [x, y] = a,
      [u, v] = b
    if (!active) {
      line('#081a39ad', 21, x, y + 7, u, v + 7)
      line('#071b32', 19, x, y, u, v)
      line('#548295', 13, x, y, u, v)
      line('#102c48', 9, x, y, u, v)
      line('#60a3b7', 2, x, y, u, v)
    } else {
      line('#fe961842', 28, x, y, u, v)
      line('#ff9c2c', 15, x, y, u, v)
      line('#ffe36d', 10, x, y, u, v)
      line('#fff9cc', 4, x, y, u, v)
    }
  }
  function links(state) {
    for (let i = 0; i < 12; i++) {
      for (const [delta, out, incoming] of [
        [1, E, W],
        [4, S, N],
      ]) {
        const j = i + delta
        if (j > 11 || (delta === 1 && i % 4 === 3)) continue
        const lit = state && state.lit.has(i) && state.board[i] & out && state.board[j] & incoming
        if (!state || lit) bridge(center(i), center(j), lit)
      }
    }
    for (let row = 0; row < 3; row++) {
      const a = center(3 + row * 4)
      if (!state || state.lights[row]) bridge(a, [1116, a[1]], !!state)
    }
  }
  function lighthouse(on) {
    if (on) {
      const g = c.createLinearGradient(0, 0, 160, 0)
      g.addColorStop(0, '#ffed95c9')
      g.addColorStop(1, '#ffd84c00')
      poly(g, 0, -52, 156, -112, 156, -20, 0, -35)
      halo(0, -46, 104, '#ffb636a8')
    }
    dot(0, 34, 39, '#071831', 12)
    poly('#081a32', -19, -28, 19, -28, 29, 34, 0, 42, -29, 34)
    poly('#7595ad', -16, -29, 16, -29, 25, 32, 0, 39, -25, 32)
    poly('#ffefcf', -16, -29, 2, -29, -2, 37, -25, 32)
    poly('#df5151', -18, -14, 19, -14, 21, 1, 0, 5, -21, 0)
    poly('#96364d', 0, 5, 20, 1, 18, -14, 1, -14)
    poly('#cf4948', -22, 13, 0, 19, 23, 13, 25, 27, 0, 33, -24, 27)
    poly('#8b374f', 0, 19, 23, 13, 25, 27, 0, 33)
    fill(-5, 21, 10, 17, ink)
    dot(0, 22, 5, ink)
    fill(-10, -10, 6, 10, on ? gold : ink)
    line(ink, 7, -24, -27, 24, -27)
    fill(-17, -61, 34, 31, ink)
    fill(-13, -56, 26, 24, on ? '#fff6a9' : '#305879')
    fill(-13, -56, 7, 24, on ? '#ffc648' : '#437493')
    fill(8, -56, 4, 24, on ? '#ffcd59' : '#143853')
    line(ink, 3, 0, -63, 0, -84)
    dot(0, -83, 4, gold)
    poly(ink, -26, -57, 0, -79, 26, -57)
    poly('#f3654f', -21, -60, 0, -76, 19, -60)
    poly('#87304e', 0, -76, 19, -60, 5, -60)
    line(ink, 2, -24, -28, -24, -39, 24, -39, 24, -28)
    if (on) {
      halo(0, -45, 59, '#ffe467f7')
      sparkle(0, -45, 26, '#fffcec')
      for (let i = 0; i < 5; i++) line('#ffdf7280', 2, -26 + i * 5, 71 + i * 6, 26 - i * 4, 71 + i * 6)
    }
  }
  function source() {
    island(130, 455, 86)
    c.save()
    c.translate(130, 400)
    halo(0, 0, 116, '#ff9424b3')
    for (let i = 0; i < 16; i++) {
      c.rotate(tau / 16)
      poly('#f4ad39', -9, -45, 0, i % 2 ? -68 : -80, 9, -45)
      poly('#ffed84', 0, -46, 0, i % 2 ? -68 : -80, 8, -45)
    }
    dot(0, 0, 57, ink)
    ring(0, 0, 50, '#ffcd55', 6)
    dot(0, 0, 42, gradient(-38, 42, '#fff8cc', '#ffcd47', '#fa6936'))
    halo(0, 0, 71, '#ffdc3cd9')
    sparkle(0, 0, 43, '#fffef3')
    c.restore()
    // A little boat, moored above the lamp.
    line('#c3dacf', 3, 157, 190, 157, 264)
    poly('#ff8e57', 158, 191, 181, 195, 158, 201)
    poly('#f9debb', 152, 199, 152, 251, 107, 251)
    poly('#ee744f', 163, 212, 188, 250, 163, 250)
    poly('#0d223c', 98, 256, 196, 256, 181, 272, 116, 272)
    line('#ce805d', 4, 103, 258, 190, 258)
    line('#9beede', 3, 111, 273, 186, 273)
    line('#8ae1da93', 2, 123, 281, 176, 281)
  }
  function mount(x, y) {
    dot(x, y + 12, 75, '#06162eb9', 72)
    dot(x, y + 7, 72, '#0a2038')
    dot(x, y, 71, gradient(y - 70, y + 72, '#b7fbef', '#438098', '#183858'))
    dot(x, y, 67, ink)
    ring(x, y, 64, '#5b7180', 2)
    for (let i = 0; i < 4; i++) {
      const a = (tau * (i + 0.5)) / 4
      dot(x + Math.cos(a) * 64, y + Math.sin(a) * 64, 3, '#ffe8a8')
    }
  }
  const board = layer(1280, 720, () => {
    landscape()
    links(null)
    for (let row = 0; row < 3; row++) island(1116, 274 + 180 * row, 84)
    bridge([130, 400], center(4), false)
    bridge([130, 400], center(4), true)
    source()
    for (let i = 0; i < 12; i++) mount(...center(i))
  })
  const lenses = new Map()
  function lens(mask, on) {
    const id = mask + (on ? 16 : 0)
    if (lenses.has(id)) return lenses.get(id)
    const image = layer(176, 176, () => {
      c.translate(88, 88)
      dot(
        0,
        0,
        60,
        gradient(-57, 58, ...(on ? ['#f4b949', '#ae5733', '#7d3c2c'] : ['#54a4af', '#256584', '#12455d'])),
      )
      dot(0, 0, 53, gradient(-50, 54, ...(on ? ['#784332', '#3d2830'] : ['#103552', '#0b213f'])))
      ring(0, 0, 56, on ? '#ffe198' : '#8fdbcc', 2)
      for (let i = 0; i < 4; i++) {
        if (mask & (1 << i)) {
          line(ink, 35, 0, -62, 0, 0)
          line(on ? '#f2851a' : '#257088', 28, 0, -64, 0, 0)
          line(on ? '#ffcc48' : '#56cfc6', 20, 0, -67, 0, 0)
          line(on ? '#fffabb' : '#aceae0', 9, 0, -68, 0, 0)
          if (on) halo(0, -54, 26, '#fff66098')
        }
        c.rotate(Math.PI / 2)
      }
      dot(0, 0, 21, on ? '#f99729' : '#319795')
      dot(0, 0, 17, on ? '#ffed85' : mint)
      dot(0, 0, 11, on ? '#fffbd8' : '#cefff7')
      dot(-2, -4, 5, '#ffffffa5', 3)
      if (on) halo(0, 0, 52, '#ffe15d8a')
    })
    lenses.set(id, image)
    return image
  }
  function drawDial(state, i, rotation = 0) {
    const [x, y] = center(i)
    c.save()
    c.translate(x, y)
    c.rotate(rotation)
    c.drawImage(lens(state.board[i], state.lit.has(i)), -88, -88)
    c.restore()
  }
  function legend(state) {
    const complete = state.won && state.level === shores.length - 1
    label(
      state.won
        ? complete
          ? 'All nine lighthouses are shining. Safe passage!'
          : 'All three are shining. Sail to the next bay!'
        : 'Tap the dials to light all three lighthouses.',
      44,
      93,
      24,
      cream,
      'left',
    )
    for (let i = 0; i < shores.length; i++) {
      const x = 441 + i * 20
      if (i === state.level) dot(x, 37, 5, gold)
      else ring(x, 37, 4, '#98b3c9', 2)
    }
    label('L I T', 1036, 35, 17, mint)
    label('T U R N S', 1175, 35, 17, mint)
    label(state.count + ' / 3', 1036, 78, 35, gold)
    label(state.moves.length, 1175, 78, 35)
    line('#8ddffe45', 2, 1100, 19, 1100, 80)
    const active = state.won || state.moves.length
    c.beginPath()
    c.roundRect(35, 564, 190, 72, 36)
    c.fillStyle = state.won ? '#ffe18b' : '#0d2a45'
    c.fill()
    stroke(active ? gold : '#446f87', 3)
    const action = state.won ? (complete ? 'Play again' : 'Next bay') : 'Undo'
    label(action, 130, 609, 26, state.won ? ink : active ? cream : '#81a4b6')
  }
  // Make a static layer without the spinning lens, then reuse it for every pose.
  function scene(state, moving = -1) {
    return layer(1280, 720, () => {
      c.drawImage(board, 0, 0)
      links(state)
      for (let i = 0; i < 12; i++) if (i !== moving) drawDial(state, i)
      for (let row = 0; row < 3; row++) {
        c.save()
        c.translate(1116, 220 + 180 * row)
        lighthouse(state.lights[row])
        c.restore()
      }
      legend(state)
    })
  }
  return {
    still(state) {
      c.drawImage(scene(state), 0, 0)
    },
    spin(state, i) {
      const still = scene(state, i)
      const [x, y] = center(i)
      return (angle) => {
        c.drawImage(still, x - 88, y - 88, 176, 176, x - 88, y - 88, 176, 176)
        drawDial(state, i, angle)
      }
    },
  }
}
