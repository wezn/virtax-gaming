// The probe appends this to Slipstream's fragment shader.
uniform sampler2D hud;
void main() {
    flightScene();
    vec2 p = gl_FragCoord.xy;
    // A native-pixel panel, dark gradient and scrolling fine particles.
    ivec2 pos = ivec2(p) - ivec2(32, 48);
    if (all(greaterThanEqual(pos, ivec2(0))) && all(lessThan(pos, ivec2(512,128)))) {
        vec4 label = texelFetch(hud, pos, 0);
        pixel.rgb = mix(pixel.rgb, label.rgb, label.a);
    }
    if (p.x < 544. && p.x >= 32. && p.y >= 176. && p.y < 240.)
        pixel.rgb = vec3(.008, .014, .03) + (p.x - 32.) / 512. * vec3(.13, .17, .19);
    if (p.x > screen.x * .68) {
        vec2 q = (p + vec2(3., 5.) * state.z) / 29.;
        float k = hash(floor(q));
        float r = length(fract(q) - vec2(k, fract(k*73.)));
        pixel.rgb += vec3(.76,.65,.42) * (1. - smoothstep(.015, .08, r)) * smoothstep(.3,.9,k);
    }
    // Large blocks survive scaling and compression. Low 16 bits count
    // real renders. The next bit reflects XTest input, followed by white.
    if (p.y < 24. && p.x < 18. * 24.) {
        int bits = int(state.z) | (int(state.w) << 16) | (1 << 17);
        pixel = vec4(vec3((bits >> int(p.x / 24.)) & 1), 1.);
    }
}
