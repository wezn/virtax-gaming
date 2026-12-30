new Phaser.Game({
  type: Phaser.CANVAS,
  width: 1280,
  height: 720,
  backgroundColor: '#102030',
  audio: { noAudio: true },
  banner: false,
  scene: {
    create() {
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
