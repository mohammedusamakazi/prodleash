// Draws the film at any moment t. Everything is a pure function of t, so frames can be made in any order.
const E = (x) => { x = Math.min(1, Math.max(0, x)); return 1 - Math.pow(1 - x, 3.2); };
const io = (x) => { x = Math.min(1, Math.max(0, x)); return x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; };
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
let line, scenes, items = [], cams = [];

// "2+0.4" is 0.4 s after sentence 2 of the scene starts, "2e" is when it ends, "end" is the scene's end.
function at(scene, when) {
  if (when === undefined) return Infinity;
  const [, n, e, plus] = /^(end|\d+)(e?)([+-][\d.]+)?$/.exec(when);
  const base = n === "end" ? scene.end : n === "0" ? scene.start : scene.sentences[n - 1][e ? "end" : "start"];
  return base + Number(plus || 0);
}

const effects = {
  up: (el, p) => { el.style.opacity = p; el.style.translate = `0 ${(1 - p) * 34}px`; },
  left: (el, p) => { el.style.opacity = p; el.style.translate = `${(1 - p) * -50}px 0`; },
  right: (el, p) => { el.style.opacity = p; el.style.translate = `${(1 - p) * 70}px 0`; },
  fade: (el, p) => { el.style.opacity = p; },
  pop: (el, p) => { el.style.opacity = Math.min(1, p * 1.6); el.style.scale = 1.22 - .22 * p; },
  draw: (el, p) => { el.style.opacity = p > 0 ? 1 : 0; el.style.strokeDashoffset = 1 - p; },
  type: (el, p, raw) => { el.textContent = el.dataset.full.slice(0, Math.round(raw * el.dataset.full.length)); },
  count: (el, p) => { el.textContent = Math.round(p * Number(el.dataset.full)).toLocaleString("en-US"); },
};

window.prepare = async (timeline, pages, facts) => {
  line = timeline;
  for (const el of $$("[data-fact]")) el.textContent = el.dataset.fact.split(".").reduce((o, k) => o[k], facts);
  scenes = timeline.scenes.map((s) => ({ ...s, el: $("#" + s.id) }));
  for (const scene of scenes) {
    for (const el of $$("[data-in]", scene.el)) {
      const fx = el.dataset.fx || "up";
      if (fx === "type" || fx === "count") el.dataset.full = el.textContent;
      if (fx === "draw") { el.setAttribute("pathLength", 1); el.style.strokeDasharray = 1; }
      items.push({ el, fx, in: at(scene, el.dataset.in), out: at(scene, el.dataset.out), long: Number(el.dataset.long || .7) });
    }
    for (const view of $$(".view", scene.el)) {
      const frame = $("iframe", view);
      frame.width = 1000; frame.height = 1500;
      await new Promise((ok) => { frame.onload = ok; frame.srcdoc = pages[view.dataset.page]; });
      frame.contentDocument.body.style.overflow = "hidden";
      cams.push({ view, scene, cam: $(".cam", view), ring: $(".ring", view), pointer: $(".pointer", view), shots: shotsOf(view, scene, frame.contentDocument) });
    }
  }
  await document.fonts.ready;
};

// A shot is "when | what to look at | zoom". What to look at is a CSS selector, or a heading's text and what follows it.
function shotsOf(view, scene, doc) {
  const base = view.clientWidth / 1000;
  return view.dataset.shots.trim().split("\n").map((row) => {
    const [when, what, zoom = "1"] = row.split("|").map((x) => x.trim());
    const z = base * zoom, h = view.clientHeight / z, w = view.clientWidth / z;
    if (what === "top") return { t: at(scene, when), z, x: (1000 - w) / 2, y: 0 };
    let r;
    if (what.startsWith("#")) {
      const head = $$("h2", doc).find((x) => x.textContent.includes(what.slice(1)));
      if (!head) throw new Error("no heading " + what);
      const a = head.getBoundingClientRect(), b = head.nextElementSibling.getBoundingClientRect();
      r = { x: b.x, y: a.y, width: b.width, height: b.bottom - a.y };
    } else {
      const found = what.startsWith("~") ? $$("tr,li,dd", doc).find((x) => x.textContent.includes(what.slice(1))) : $(what, doc);
      if (!found) throw new Error("not on the page: " + what);
      r = found.getBoundingClientRect();
    }
    const x = 16; // with a zoom of 1.08 this shows the full width of the text
    return { t: at(scene, when), z, x, y: Math.max(0, r.y + r.height / 2 - h / 2), ring: r };
  });
}

function drawCam({ cam, ring, pointer, shots, view, scene }, t) {
  const i = Math.max(0, shots.findLastIndex((s) => s.t <= t));
  const b = shots[i], a = shots[i - 1] || b, p = io((t - b.t) / 1.1);
  const mix = (k) => a[k] + (b[k] - a[k]) * p;
  cam.style.transform = `scale(${mix("z")}) translate(${-mix("x")}px, ${-mix("y")}px)`;
  const on = b.ring && p > .55;
  ring.style.opacity = on ? Math.min(1, (p - .55) * 3) : 0;
  if (b.ring) Object.assign(ring.style, { left: b.ring.x - 8 + "px", top: b.ring.y - 4 + "px", width: b.ring.width + 16 + "px", height: b.ring.height + 8 + "px" });
  if (pointer) {
    const click = at(scene, view.dataset.click), q = io((t - click + 1.1) / 1.0), press = Math.abs(t - click - .12) < .14;
    pointer.style.opacity = E((t - click + 1.2) / .3);
    pointer.style.left = b.ring ? b.ring.x + b.ring.width * .6 + (1 - q) * 260 + "px" : 0;
    pointer.style.top = b.ring ? b.ring.y + b.ring.height * .6 + (1 - q) * 160 + "px" : 0;
    pointer.style.scale = press ? .8 : 1;
  }
}

window.seek = (t) => {
  let said = "";
  scenes.forEach((s, i) => {
    const first = i === 0, last = i === scenes.length - 1;
    const p = Math.min(first ? E(t / .8) : E((t - s.start) / .5), last ? E((s.end - t) / 1.2) : E((s.end - t) / .35));
    s.el.style.opacity = p; s.el.style.visibility = p > 0 ? "visible" : "hidden";
    for (const x of s.sentences) if (t >= x.start - .08 && t < x.end + .28) said = x.text;
  });
  for (const x of items) {
    const p = E((t - x.in) / x.long), raw = Math.min(1, Math.max(0, (t - x.in) / x.long));
    effects[x.fx](x.el, p, raw);
    if (t > x.out) { x.el.style.opacity = 1 - E((t - x.out) / .4); }
  }
  for (const c of cams) if (t > c.scene.start - 1 && t < c.scene.end + 1) drawCam(c, t);
  const caption = $("#caption span"); caption.textContent = said; caption.style.visibility = said ? "visible" : "hidden";
  $("#bar").style.width = (t / line.seconds) * 100 + "%";
  $("#bg").style.transform = `scale(1.12) translate(${Math.sin(t / 17) * 28}px, ${Math.cos(t / 13) * 20}px)`;
  $("#mark").style.opacity = E((t - scenes[2].start) / .6) * E((scenes.at(-1).sentences[2].start - t) / .5);
};
