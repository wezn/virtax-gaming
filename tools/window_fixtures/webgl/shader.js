const gl = document.querySelector('canvas').getContext('webgl2', {
  antialias: false,
  preserveDrawingBuffer: true,
})
if (!gl) throw Error('WebGL 2 is required')
const program = gl.createProgram()
function attach(type, code) {
  const shader = gl.createShader(type)
  gl.shaderSource(shader, code)
  gl.compileShader(shader)
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(shader))
  gl.attachShader(program, shader)
}

attach(
  gl.VERTEX_SHADER,
  `#version 300 es
  uniform vec2 center;
  void main() {
    vec2 corner = vec2(gl_VertexID & 1, gl_VertexID >> 1);
    vec2 pixel = center + 48.0 * (corner - 0.5);
    gl_Position = vec4(pixel / vec2(640.0, -360.0) + vec2(-1.0, 1.0), 0.0, 1.0);
  }`,
)
attach(
  gl.FRAGMENT_SHADER,
  `#version 300 es
  precision highp float;
  out vec4 color;
  void main() {
    color = vec4(240.0, 192.0, 64.0, 255.0) / 255.0;
  }`,
)
gl.linkProgram(program)
if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program))
gl.useProgram(program)
gl.disable(gl.DITHER)
gl.clearColor(16 / 255, 32 / 255, 48 / 255, 1)
const center = gl.getUniformLocation(program, 'center')
let x = 640,
  y = 360
function draw() {
  gl.clear(gl.COLOR_BUFFER_BIT)
  gl.uniform2f(center, x, y)
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
}
document.addEventListener('keydown', (event) => {
  if (event.repeat) return
  if (event.key === 'ArrowLeft') x -= 64
  if (event.key === 'ArrowRight') x += 64
  if (event.key === 'ArrowUp') y -= 64
  if (event.key === 'ArrowDown') y += 64
  event.preventDefault()
  draw()
})
draw()
