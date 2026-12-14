// Pixel flock and the record for permit-41. Each small cube is projected separately.
const fleece = [
  '       #######       ',
  '     ###########     ',
  '    ##############   ',
  '  #########..######  ',
  ' ###...############# ',
  '##..o...######.####  ',
  '#......############# ',
  '#.....#############  ',
  ' ######.##########   ',
  '     ####  ######    ',
  '     ## #    ## #    ',
  '    ## #    ## #     ',
]
function drawScene(c, t, phase, tilt = 0) {
  const { PI, cos, sin } = Math,
    bad = phase > 1,
    mint = '#78f4d3',
    coral = '#ff9b86',
    ice = '#98dfff',
    status = bad ? coral : mint
  function text(s, x, y, n, col, mono = false) {
    c.fillStyle = col
    c.letterSpacing = mono ? '0px' : -0.045 * n + 'px'
    c.font = mono ? '500 ' + n + 'px Plex,monospace' : '700 ' + n + 'px Display,sans-serif'
    c.fillText(s, x, y)
  }
  function face(a, b, d, e, col) {
    c.fillStyle = col
    c.beginPath()
    c.moveTo(...a)
    for (let p of [b, d, e]) c.lineTo(...p)
    c.closePath()
    c.fill()
  }
  function cube(x, y, r, alpha, i, col) {
    const dx = r * (0.22 + tilt * 0.16),
      dy = -r * 0.22
    c.globalAlpha = alpha
    face([x, y], [x + dx, y + dy], [x + r + dx, y + dy], [x + r, y], i ? '#92dfff' : '#ffffff')
    face(
      [x + r, y],
      [x + r + dx, y + dy],
      [x + r + dx, y + r + dy],
      [x + r, y + r],
      i ? '#2767de' : '#79a7d7',
    )
    c.fillStyle = col
    c.fillRect(x, y, r + 0.16, r + 0.16)
    c.globalAlpha = 1
  }
  c.save()
  c.translate(8 * tilt, 0)
  let g = c.createRadialGradient(349, 227, 10, 347, 245, 315)
  g.addColorStop(0, '#0f4aba99')
  g.addColorStop(0.65, '#0348c635')
  g.addColorStop(1, '#0031b500')
  c.fillStyle = g
  c.fillRect(0, 0, 660, 540)
  for (let j = 0; j < 39; j++) {
    const y = j * 5 - 89,
      spread = sin(j * 0.51 + t * 0.8) * 20
    c.strokeStyle = 'rgba(92,167,255,' + (0.11 + 0.1 * cos(j * 0.42 + t)) + ')'
    c.lineWidth = j % 10 ? 0.8 : 1.6
    c.beginPath()
    c.moveTo(25, 318 + y)
    c.bezierCurveTo(295, 252 - y * 0.2, 437, 478 + y * 0.3 + spread, 650, 104 + y)
    c.stroke()
  }
  c.save()
  c.translate(104, 49 + 8 * sin(t * 1.5))
  c.rotate(-0.085 + tilt * 0.07)
  for (let i = 0; i < 100; i++) {
    let x = (i * 57.84 + t * 18) % 223,
      y = (i * 67.75) % 240
    let s = 4 + 8 * (0.5 + 0.5 * sin(i * 11.5))
    cube(
      310 + x,
      y + sin(t * 1.8 + i) * 12,
      s,
      (1 - x / 230) * 0.95,
      true,
      i % 3 === 0 ? '#72ceff' : '#3275ff',
    )
  }
  fleece.forEach((row, j) =>
    [...row].forEach((v, i) => {
      if (v === ' ' || v === '.') return
      const z = sin(41 * i + 18.7 * j),
        fade = Math.max(0, (i - 12) / 7),
        s = 19.8
      const q = fade * fade * (bad ? 1.2 : 0.55) * (0.73 + sin(t * 1.9 + z) * 0.25)
      cube(
        i * s + q * (58 + 68 * z),
        j * s + q * (47 * z - 30),
        s * (0.94 - 0.31 * q),
        1 - q * 0.47,
        q > 0.24,
        v === 'o' ? mint : q > 0.3 ? '#439aff' : j > 8 ? '#b5dafa' : z < -0.77 ? '#c9e7ff' : '#fff9e8',
      )
    }),
  )
  c.restore()
  c.save()
  c.translate(337, 395 + sin(t * 1.25) * 6)
  c.rotate(-0.06 + 0.026 * sin(t) + 0.055 * tilt)
  c.transform(1, 0, -0.065, 1, 0, 0)
  c.shadowColor = bad ? '#ed60433c' : '#0ed8ac4b'
  c.shadowBlur = 45
  g = c.createLinearGradient(-232, -80, 242, 70)
  g.addColorStop(0, bad ? '#502937' : '#104049')
  g.addColorStop(0.45, '#0b1e36')
  g.addColorStop(0.8, '#132c50')
  g.addColorStop(1, bad ? '#44263a' : '#0b3547')
  c.beginPath()
  c.roundRect(-247, -90, 494, 181, 26)
  c.fillStyle = g
  c.fill()
  c.shadowBlur = 0
  c.lineWidth = 2.5
  c.strokeStyle = status
  c.stroke()
  c.save()
  c.clip()
  let x = sin(t * 1.09) * 319
  g = c.createLinearGradient(x - 110, 0, x + 60, 42)
  g.addColorStop(0, '#ffffff00')
  g.addColorStop(0.57, '#ffffff0d')
  g.addColorStop(0.68, '#ffffff30')
  g.addColorStop(1, '#ffffff00')
  c.fillStyle = g
  c.fillRect(-248, -91, 496, 182)
  c.restore()
  text('permit-41', -213, -38, 26, '#eaf4ff', true)
  text('v3  /  PASS', 60, -38, 22, ice, true)
  c.fillStyle = '#7bace95c'
  c.fillRect(-213, -16, 427, 1)
  text(phase === 3 ? 'Still revoked' : bad ? 'Revoked' : 'Authorized', -214, 51, 56, status)
  c.strokeStyle = status
  c.lineWidth = 4
  c.lineCap = 'round'
  c.beginPath()
  c.arc(181, 31, 28, 0, 2 * PI)
  c.stroke()
  c.beginPath()
  c.moveTo(169, bad ? 19 : 30)
  c.lineTo(bad ? 193 : 178, bad ? 43 : 40)
  if (bad) c.moveTo(169, 43)
  c.lineTo(193, 19)
  c.stroke()
  c.restore()
  c.restore()
}
