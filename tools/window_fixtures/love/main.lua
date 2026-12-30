local x, y = 308, 168

function love.keypressed(key, scancode, repeated)
    if repeated then return end
    if key == "left"  then x = x - 32 end
    if key == "right" then x = x + 32 end
    if key == "up"    then y = y - 32 end
    if key == "down"  then y = y + 32 end
end

function love.draw()
    love.graphics.clear(16 / 255, 32 / 255, 48 / 255)
    love.graphics.setColor(240 / 255, 192 / 255, 64 / 255)
    love.graphics.rectangle("fill", x, y, 24, 24)
end
