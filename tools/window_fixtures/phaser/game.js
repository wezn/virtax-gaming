const renderer = document.currentScript.dataset.renderer === 'webgl' ? Phaser.WEBGL : Phaser.CANVAS
new Phaser.Game({
  type: renderer,
  width: 1280,
  height: 720,
  // Compare integer pixels across GPU and software rasterizers. With MSAA,
  // edge coverage on a single column can differ between the two.
  antialiasGL: false,
  backgroundColor: '#102030',
  audio: { noAudio: true },
  banner: false,
  scene: {
    create() {
      if (this.game.renderer.type !== renderer) throw Error('Phaser used a fallback renderer')
      const square = this.add.rectangle(640, 360, 48, 48, 0xf0c040)
      this.input.keyboard.on('keydown', (event) => {
        if (event.repeat) return
        if (event.key === 'ArrowLeft') square.x -= 64
        if (event.key === 'ArrowRight') square.x += 64
        if (event.key === 'ArrowUp') square.y -= 64
        if (event.key === 'ArrowDown') square.y += 64
      })
    },
  },
})
