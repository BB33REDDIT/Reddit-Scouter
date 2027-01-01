// The night sky: a shaded moon in tonight's real phase, and the home screen's starfield.
const calmMotion = matchMedia("(prefers-reduced-motion: reduce)");

// 0 = new, 0.5 = full, counted from the new moon of 6 January 2000
function moonPhase(date) {
    const days = (date - Date.UTC(2000, 0, 6, 18, 14)) / 86400000;
    return (((days / 29.530588853) % 1) + 1) % 1;
}

function hash3(x, y, z) {
    let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(z, 1274126177);
    h = Math.imul(h ^ (h >>> 13), 1103515245);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

function noise3(x, y, z) {
    const xi = Math.floor(x), yi = Math.floor(y), zi = Math.floor(z);
    const ease = (t) => t * t * (3 - 2 * t), mix = (a, b, t) => a + (b - a) * t;
    const u = ease(x - xi), v = ease(y - yi), w = ease(z - zi);
    const row = (j, k) => mix(hash3(xi, yi + j, zi + k), hash3(xi + 1, yi + j, zi + k), u);
    return mix(mix(row(0, 0), row(1, 0), v), mix(row(0, 1), row(1, 1), v), w);
}

function roughness(x, y, z, octaves) {
    let sum = 0, size = 0.5, total = 0;
    for (let i = 0; i < octaves; i++) {
        sum += noise3(x, y, z) * size;
        total += size;
        size /= 2;
        x *= 2.1; y *= 2.1; z *= 2.1;
    }
    return sum / total;
}

const CRATERS = Array.from({ length: 220 }, (_, i) => {
    const z = hash3(i, 1, 7), angle = hash3(i, 2, 7) * Math.PI * 2, flat = Math.sqrt(1 - z * z);
    const radius = 0.012 + hash3(i, 3, 7) ** 6 * 0.1;
    return [Math.cos(angle) * flat, Math.sin(angle) * flat, z, radius, 1 - (radius * 1.5) ** 2 / 2];
});

function renderMoon(canvas, phase) {
    const size = canvas.width, r = size / 2 - 1, small = size < 100;
    const ctx = canvas.getContext("2d");
    const img = ctx.createImageData(size, size);
    const sunX = Math.sin(phase * Math.PI * 2), sunZ = -Math.cos(phase * Math.PI * 2);

    for (let py = 0; py < size; py++) {
        for (let px = 0; px < size; px++) {
            const x = (px + 0.5 - size / 2) / r, y = (py + 0.5 - size / 2) / r, d = Math.hypot(x, y);
            if (d >= 1) continue;
            const z = Math.sqrt(1 - d * d);
            let nx = x, nz = z;
            const detailed = !small && x * sunX + z * sunZ > -0.1;
            if (detailed) {
                for (const [cx, cy, cz, radius, edge] of CRATERS) {
                    const near = x * cx + y * cy + z * cz;
                    if (near < edge) continue;
                    const t = Math.sqrt(Math.max(0, 2 - 2 * near)) / radius;
                    if (t < 0.01) continue;
                    // Slope of a smooth bowl with a raised rim: walls face inward, the rim's far side outward
                    const bowl = t < 1 ? t * (1 - t * t) * 0.95 : 0;
                    const rim = (t - 1) * Math.exp(-(((t - 1) / 0.2) ** 2)) * 1.8;
                    const lean = (rim - bowl) / (t * radius);
                    nx += (x - cx) * lean;
                    nz += (z - cz) * lean;
                }
            }
            const seas = roughness(x * 1.7 + 5, y * 1.7 + 2, z * 1.7, small ? 2 : 4);
            const sea = Math.min(1, Math.max(0, (seas - 0.47) / 0.12));
            const ground = 0.95 - sea * 0.42 + (!detailed ? 0 : (roughness(x * 14, y * 14, z * 14, 2) - 0.5) * 0.22);
            const light = Math.max(0, nx * sunX + nz * sunZ) ** (small ? 0.35 : 0.65) + (small ? 0.1 : 0.035);
            const shade = Math.min(1, light * ground) * 255, i = (py * size + px) * 4;
            img.data[i] = shade;
            img.data[i + 1] = shade * 0.975;
            img.data[i + 2] = shade * 0.915;
            img.data[i + 3] = Math.min(1, (1 - d) * r) * 255;
        }
    }
    ctx.putImageData(img, 0, 0);
}

// Loading indicator: cycles through the phases, and stops on a full moon
function spinMoon(canvas) {
    let frame = 0, last = 0;
    renderMoon(canvas, 0.35);
    const tick = (now) => {
        frame = requestAnimationFrame(tick);
        if (now - last < 40) return;
        last = now;
        renderMoon(canvas, (now / 3000) % 1);
    };
    if (!calmMotion.matches) frame = requestAnimationFrame(tick);
    return () => {
        cancelAnimationFrame(frame);
        renderMoon(canvas, 0.5);
    };
}

// One streak with a fading tail, falling to the lower right; color is "r, g, b"
function drawMeteor(ctx, x, y, length, alpha, color) {
    const tailX = x - length, tailY = y - length * 0.405;
    const trail = ctx.createLinearGradient(x, y, tailX, tailY);
    trail.addColorStop(0, `rgba(${color}, 1)`);
    trail.addColorStop(1, `rgba(${color}, 0)`);
    ctx.globalAlpha = Math.max(0, alpha);
    ctx.strokeStyle = trail;
    ctx.lineWidth = 1 + length / 130;
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(tailX, tailY);
    ctx.stroke();
}

// A few seconds of meteors across the whole window, on any screen; clicks pass through it
let endShower = null;

function meteorShower() {
    endShower?.();
    if (calmMotion.matches) return;
    const canvas = document.createElement("canvas"), ctx = canvas.getContext("2d");
    const w = innerWidth, h = innerHeight, dpr = Math.min(2, devicePixelRatio || 1);
    canvas.className = "meteors";
    canvas.setAttribute("aria-hidden", "true");
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.scale(dpr, dpr);
    ctx.lineCap = "round";
    document.body.append(canvas);

    const meteors = Array.from({ length: 70 }, () => {
        const near = Math.random() ** 2; // mostly far, small and slow; a few close, long and fast
        return {
            x: Math.random() * w * 1.3 - w * 0.35, y: Math.random() * h * 0.75 - h * 0.15,
            start: Math.random() ** 0.8 * 4200, life: 1100 - near * 400, reach: 260 + near * 620, length: 70 + near * 230,
            color: Math.random() < 0.6 ? "255, 168, 120" : "255, 240, 225"
        };
    });
    const began = performance.now();
    let frame = requestAnimationFrame(function draw(now) {
        ctx.clearRect(0, 0, w, h);
        let left = 0;
        for (const m of meteors) {
            const age = (now - began - m.start) / m.life;
            if (age >= 1) continue;
            left++;
            if (age > 0) drawMeteor(ctx, m.x + age * m.reach, m.y + age * m.reach * 0.405, m.length, Math.sin(age * Math.PI), m.color);
        }
        if (left) frame = requestAnimationFrame(draw);
        else endShower();
    });
    endShower = () => {
        cancelAnimationFrame(frame);
        canvas.remove();
        endShower = null;
    };
}

// Runs only on the home screen. On the results screen every star is a real post or comment.
function startSky() {
    const canvas = document.getElementById("sky"), ctx = canvas.getContext("2d");
    const onHome = () => !document.body.matches(".loaded, .waiting");
    const stars = Array.from({ length: 260 }, (_, i) => ({
        x: hash3(i, 1, 1), y: hash3(i, 2, 1), r: 0.35 + hash3(i, 3, 1) ** 6 * 1.5,
        color: ["#ffffff", "#ffffff", "#bcd0ff", "#ffd9a8"][Math.floor(hash3(i, 4, 1) * 4)],
        pace: 0.4 + hash3(i, 5, 1) * 1.6
    }));
    let shot = null, nextShot = 3500;

    const draw = (now) => {
        if (!onHome()) return;
        const w = canvas.clientWidth, h = canvas.clientHeight, dpr = Math.min(2, devicePixelRatio || 1);
        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
            canvas.width = Math.round(w * dpr);
            canvas.height = Math.round(h * dpr);
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);
        for (const s of stars) {
            ctx.globalAlpha = calmMotion.matches ? 0.75 : 0.6 + 0.4 * Math.sin(now / 1000 * s.pace + s.x * 40);
            ctx.fillStyle = s.color;
            ctx.beginPath();
            ctx.arc(s.x * w, s.y * h, s.r, 0, Math.PI * 2);
            ctx.fill();
        }
        if (calmMotion.matches) return;

        if (!shot && now > nextShot) shot = { x: (0.1 + Math.random() * 0.5) * w, y: Math.random() * 0.3 * h, t: now };
        if (shot) {
            const age = (now - shot.t) / 900;
            drawMeteor(ctx, shot.x + age * 420, shot.y + age * 170, 130, Math.sin(Math.min(1, age) * Math.PI), "255, 255, 255");
            if (age >= 1) { shot = null; nextShot = now + 6000 + Math.random() * 7000; }
        }
        requestAnimationFrame(draw);
    };
    requestAnimationFrame(draw);
    if (calmMotion.matches) addEventListener("resize", () => requestAnimationFrame(draw));
}

// Keeps a sliver lit around new moon, when the real one would be invisible
function moonTonight() {
    return Math.min(0.92, Math.max(0.08, moonPhase(new Date())));
}

// The big moon is drawn once into moonFace, then tinted from there: 0 is normal, 1 a full blood moon
const moonFace = document.createElement("canvas");
let blood = 0;
let bloodFrame = 0;

function setMoonPhase(phase) {
    const canvas = document.getElementById("moon");
    moonFace.width = canvas.width;
    moonFace.height = canvas.height;
    renderMoon(moonFace, phase);
    tintMoon();
}

function tintMoon() {
    const canvas = document.getElementById("moon"), ctx = canvas.getContext("2d"), size = canvas.width;
    ctx.globalCompositeOperation = "copy";
    ctx.globalAlpha = 1;
    ctx.drawImage(moonFace, 0, 0);
    if (blood > 0) {
        // Copper where the last sunlight grazes the edge, deep red in the middle of the shadow
        const shadow = ctx.createRadialGradient(size * 0.62, size * 0.4, size * 0.05, size * 0.5, size * 0.5, size * 0.56);
        shadow.addColorStop(0, "#7a1408");
        shadow.addColorStop(0.6, "#b32c12");
        shadow.addColorStop(1, "#f0764a");
        ctx.globalCompositeOperation = "multiply";
        ctx.globalAlpha = blood;
        ctx.fillStyle = shadow;
        ctx.fillRect(0, 0, size, size);
        ctx.globalCompositeOperation = "destination-in"; // keep the fill inside the disc
        ctx.globalAlpha = 1;
        ctx.drawImage(moonFace, 0, 0);
    }
}

function bloodTo(target) {
    cancelAnimationFrame(bloodFrame);
    const step = () => {
        const left = target - blood;
        blood = calmMotion.matches || Math.abs(left) < 0.01 ? target : blood + left * 0.14;
        tintMoon();
        if (blood !== target) bloodFrame = requestAnimationFrame(step);
    };
    step();
}

setMoonPhase(moonTonight());
startSky();
