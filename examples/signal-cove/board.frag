#version 330 core
// Signal Cove. Draw a 320 by 180 seaside postcard with the first row at the top.
uniform ivec4 board;  // previous lamps, new lamps, moves left, phase
uniform float progress;
out vec4 color;

vec3 rgb(int n) {
    return vec3(n >> 16, (n >> 8) & 255, n & 255) / 255.;
}
float noiseAt(vec2 p) {
    uvec2 n = uvec2(ivec2(floor(p)));
    uint value = n.x * 1664525u + n.y * 1013904223u;
    value = (value ^ (value >> 15u)) * 2246822519u;
    return float(value >> 16u) / 65536.;
}
bool box(vec2 p, float x, float y) {
    return abs(p.x) <= x && abs(p.y) <= y;
}
float lamp(int i) {
    return mix(float((board.x >> i) & 1), float((board.y >> i) & 1), progress);
}
vec2 beacon(int i) {
    return vec2(59 + i * 101, i == 1 ? 50 : 65);
}

vec3 sky(vec2 p) {
    float x = p.x, y = p.y;
    vec3 c = mix(rgb(0x132355), rgb(0x785690), smoothstep(0., 77., y));
    c = mix(c, rgb(0xff977b), smoothstep(52., 102., y));
    // Narrow cloud banks at different elevations.
    vec2 wind = vec2(x + floor(y / 11.) * 97., y);
    if (y > 34. && noiseAt(wind / vec2(31, 5)) > .73 &&
        noiseAt(wind / vec2(8, 3)) > .32)
        c = mix(c, rgb(0xffb58f), .11 + .17 * y / 110.);
    if (y < 68.) {
        vec2 cell = floor(p / 17.);
        vec2 d = mod(p, 17.) - 3. - floor(11. * vec2(noiseAt(cell), noiseAt(cell + 53.)));
        if (length(d) < 1. || (noiseAt(cell + 122.) > .92 &&
            min(abs(d.x), abs(d.y)) == 0. && length(d) <= 2.))
            c = mix(c, rgb(0xffeac2), .35 + noiseAt(cell + 7.) * .65);
    }
    vec2 moon = p - vec2(217, 28);
    c += rgb(0x58404c) * (1. - smoothstep(0., 26., length(moon)));
    if (length(moon) < 11. && length(moon - vec2(5, -4)) > 9.5)
        c = rgb(0xffefc6);
    for (int i = 0; i < 3; i++) {
        vec2 q = p - beacon(i);
        float distance = abs(q.x);
        float edge = abs(q.y + distance * .24) - .12 * distance - 2.;
        c += lamp(i) * (1. - smoothstep(-1., 1., edge)) *
             (1. - smoothstep(8., 98., distance)) * rgb(0x795441);
    }
    // Two ranges of distant headlands. The town sits just above the water line.
    float ridge = 79. + 10. * sin(.045 * x) + 4. * sin(.104 * x) + 3. * sin(.23 * x);
    if (y >= floor(ridge)) c = rgb(0x745484);
    ridge = 90. + 6. * sin(.04 * x - 1.) + 4. * sin(.111 * x + .5) + 2. * sin(.27 * x);
    if (y >= floor(ridge)) c = rgb(0x403f71);
    float house = noiseAt(vec2(floor(x / 5.), 1));
    if (y > 105. - floor(house * 10.)) {
        c = rgb(0x27345d);
        if (mod(x, 5.) == 2. && mod(y, 4.) == 0. && noiseAt(p) > .52) c = rgb(0xffb86c);
    }
    return c;
}

vec3 sea(vec2 p) {
    float depth = (p.y - 106.) / 74.;
    vec3 c = mix(rgb(0x546a9b), rgb(0x092744), smoothstep(0., 1., depth));
    float shift = noiseAt(vec2(0., p.y)) * 160.;
    float ripple = noiseAt(vec2((p.x + shift) / floor(3. + 9. * depth), p.y));
    if (ripple > .84) c += rgb(0x22405a);
    if (ripple < .23) c *= .80;
    for (int i = 0; i < 3; i++) {
        float dx = abs(p.x - beacon(i).x + (shift - 80.) * .09);
        if (dx < 12. + 23. * depth && ripple > .46)
            c = mix(c, rgb(0xffb655), lamp(i) * (.33 + .60 * ripple) *
                    (1. - smoothstep(0., 34., dx)) * (1. - .57 * depth));
    }
    return c;
}

// The three large marks match the keyboard shortcuts and button order.
bool number(vec2 q, int i) {
    ivec2 cell = ivec2(floor((q + vec2(3, 5)) / 2.));
    if (cell.x < 0 || cell.x > 2 || cell.y < 0 || cell.y > 4) return false;
    int digits[3] = int[3](29850, 29671, 31207);
    return ((digits[i] >> (cell.x + cell.y * 3)) & 1) != 0;
}

vec3 tower(vec3 c, vec2 q, int i) {
    float x = q.x, a = abs(x), y = q.y, light = lamp(i);
    vec3 ink = rgb(0x101f3e), slate = rgb(0x344365);
    vec3 ivory = x < -4. ? rgb(0xfff4c9) : x < 6. ? rgb(0xffd492) : rgb(0xca806e);
    vec3 red = x < -4. ? rgb(0xff886a) : x < 6. ? rgb(0xe94e48) : rgb(0x982f4c);
    // Rocks and foamy surf.
    float ground = 53. + floor(a * .19) + floor(4. * noiseAt(vec2(floor((x+63.)/6.), i)));
    float coast = a + max(0., y - 66.) * 8.;
    if (y >= ground && coast < 49.) {
        c = y > 66. && coast > 27. ? rgb(0x6bc0c9) : ink;
        if (y <= ground + 3.) c = rgb(0x416581);
        if (y < 66. && a < 40. && y > ground + 3. && mod(x + y * 2., 15.) < 3.) c = rgb(0x273553);
    }
    // House beside each tower.
    vec2 h = vec2((i == 2 ? -x : x) - 21., y - 52.);
    if (box(h, 10., 7.)) c = ivory;
    if (box(h - vec2(0, -7), 13., 4.) && abs(h.x) <= 14. + h.y * .69) c = red;
    if (box(h, 12., 1.) && abs(h.x) > 2. && abs(h.x) < 8.) c = ink;
    if (box(h - vec2(0, 5), 11., 2.)) c = slate;
    // Lantern tower, striped in coral and ivory.
    float radius = 8. + floor(y * .105);
    if (y > 8. && y <= 58. && a <= radius + 1.) {
        c = a > radius ? ink : (y < 18. || (y > 36. && y <= 45.) ? red : ivory);
        if (number(q - vec2(0, 27), i)) c = ink;
        if (y >= 49. && a <= 3.) c = ink;
        if (y >= 51. && y <= 54. && a <= 1.) c = mix(slate, rgb(0xffbc52), light);
    }
    if (box(q - vec2(0, 58), 16., 2.)) c = ink;
    if (a <= 1. && y >= -20. && y <= -10.) c = ink;
    if (y >= -20. && y < -16. && x >= 1. && x < 9.) c = rgb(0xff7459);
    if (y >= -16. && y <= -7. && a <= (y + 17.) * 1.42) c = x < 3. ? red : rgb(0xad3649);
    if (box(q - vec2(0, -7), 13., 1.) || box(q - vec2(0, 8), 14., 2.)) c = ink;
    if (box(q, 10., 6.)) {
        c = mix(rgb(0x213359), rgb(0xff990d), light);
        if (abs(x) >= 8.) c = ink;
        else if (abs(x + y * .7) < 2.) c = mix(rgb(0x42577e), rgb(0xffdf64), light);
        if (length(q) < 5.1) c = mix(rgb(0x34476a), rgb(0xfff9b4), light);
    }
    if (y >= 3. && y <= 8. && a >= 10. && a <= 15. && (y == 3. || mod(a, 5.) == 0.)) c = ink;
    float glow = 1. - smoothstep(0., 25., length(q));
    c += rgb(0xff8026) * light * glow * glow * .70;
    if (board.w == 1) {
        vec2 spark = vec2(abs(x) - 21., y + 9.);
        if (abs(spark.x) * 2. + abs(spark.y) < 5.) c = rgb(0xfff9bd);
    }
    return c;
}

void main() {
    vec2 p = floor(gl_FragCoord.xy / 4.);
    vec3 c = p.y < 106. ? sky(p) : sea(p);
    for (int i = 0; i < 3; i++) c = tower(c, p - beacon(i), i);
    // A sailboat comes home as the lights switch on.
    float lights = lamp(0) + lamp(1) + lamp(2);
    vec2 boat = p - floor(vec2(18. + 29. * lights, 151. - 2. * lights));
    if (boat.y >= 0. && boat.y <= 4. && abs(boat.x) <= 13. - boat.y) c = rgb(0x101a37);
    if (boat.y == 0. && abs(boat.x) < 13.) c = rgb(0xff7850);
    if (boat.y < 0. && boat.y >= -19. && boat.x == 0.) c = rgb(0x17254a);
    if (boat.y < -2. && boat.y > -18. && boat.x > 0. && boat.x <= 12. + boat.y * .64) c = rgb(0xffefbf);
    if (boat.y < -2. && boat.y > -14. && boat.x < 0. && -boat.x <= 11. + boat.y * .68) c = rgb(0xf9a66c);
    // Five charges remain at the start. Spent charges have a hollow center.
    vec2 q = p - vec2(160, 164);
    if (box(q, 43., 9.) && abs(q.x) + abs(q.y) <= 48.) {
        c = rgb(0x0b1b35);
        if (abs(q.y) == 9. || abs(q.x) == 43. || abs(q.x) + abs(q.y) == 48.) c = rgb(0x517590);
        vec2 bolt = q - vec2(-30, 0);
        if (abs(bolt.y) <= 5. && abs(bolt.x + bolt.y * .55 - (bolt.y < 0. ? -1. : 1.)) < 2.5)
            c = rgb(0xffca58);
        for (int i = 0; i < 5; i++) {
            float r = length(q - vec2(-16 + 12 * i, 0));
            if (r < 4. && (i < board.z || r > 2.)) c = i < board.z ? rgb(0xffdb78) : rgb(0x617594);
        }
    }
    color = vec4(c, 1.);
}
