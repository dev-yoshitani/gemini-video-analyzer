// The contact sheet shows the recorded result in sample/*.json. Nothing here talks to another site.
const root = document.documentElement;
const $ = (selector) => document.querySelector(selector), $$ = (selector) => [...document.querySelectorAll(selector)];
const sheet = $("#sheet"), seek = $("#seek"), loupe = $(".viewer").cloneNode(true);
loupe.querySelector("input").remove(); loupe.classList.add("loupe"); loupe.setAttribute("aria-hidden", "true"); loupe.hidden = true;
$(".contact").append(loupe);
const words = {
  ja: { title: "Gemini Video Analyzer | 録画を、あとで読めるPDFに", seek: "見本の録画の時刻", pick: "選ぶ", skip: "選ばない", same: "前の場面とほぼ同じ", first: "最初の場面", changed: "画面が大きく変わった", change: "変化", picked: "選ばれた場面", copied: "コピーしました", select: "選択しました", colon: "：" },
  en: { title: "Gemini Video Analyzer | Turn a recording into a PDF", seek: "Time in the sample recording", pick: "Chosen", skip: "Passed over", same: "almost the same as the previous scene", first: "the first scene", changed: "the screen changed a lot", change: "change", picked: "Chosen scenes", copied: "Copied", select: "Selected", colon: ": " },
};
const STEP = 2, FRAMES = 90;   // One frame every two seconds; the program itself looked four times a second.
let sample, text = words.ja, run = 0;

const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
const change = (i) => Math.max(...sample.scores.slice(i * 8, i * 8 + 8));
const pickAt = (i) => sample.picks.find(([at]) => at === i * STEP);

function reason(i) {
  const pick = pickAt(i), note = sample.notes[i * STEP];
  if (!pick) return `${text.skip}${text.colon}${note || text.same}`;
  return `${text.pick}${text.colon}${note || (i ? text.changed : text.first)}`;
}

const write = (part, content) => { for (const place of $$(`.viewer .${part}`)) place.textContent = content; };

function show(i) {
  const at = i * STEP, slide = sample.slides.findLast((from) => from <= at), size = change(i), [from, to, message] = sample.toast;
  const picture = `sample/${root.lang}-${String(slide).padStart(3, "0")}.webp`;
  for (const image of $$(".viewer img")) if (image.getAttribute("src") !== picture) image.src = picture;
  write("caption", sample.speech.find(([from, to]) => from <= at && at < to)?.[2] || "");
  write("toast", from <= at && at < to ? message : "");
  write("time", clock(at));
  write("why", reason(i));
  write("score", i ? size.toFixed(2) : "");
  for (const score of $$(".viewer .score")) { score.dataset.label = i ? text.change : ""; score.classList.toggle("over", size > sample.limit); }
  seek.value = i;
  seek.setAttribute("aria-valuetext", `${clock(at)} ${reason(i)}`);
  sheet.querySelector(".now")?.classList.remove("now");
  sheet.children[i].classList.add("now");
}

function build() {
  const height = (score) => 15 * Math.sqrt(Math.min(1, score));   // A square root keeps the small changes visible.
  sheet.style.setProperty("--picture", `url(${new URL(`sample/sheet-${root.lang}.webp`, document.baseURI)})`);
  $("#border").style.setProperty("--picture", sheet.style.getPropertyValue("--picture"));
  sheet.innerHTML = Array.from({ length: FRAMES }, (_, i) => {
    const line = sample.scores.slice(i * 8, i * 8 + 8).map((score, k) => `V${(15 - Math.max(.8, height(i || k ? score : 0))).toFixed(1)}H${(k + 1) * 12.5}`).join("");
    const note = sample.notes[i * STEP];
    return `<li data-time="${i % 5 ? "" : clock(i * STEP)}" style="--c:${i % 10};--r:${Math.floor(i / 10)}"><div class="shot"></div>
      <svg class="track" viewBox="0 0 100 15" preserveAspectRatio="none"><path d="M0 15${line}V15Z"/><line x1="0" x2="100" y1="${15 - height(sample.limit)}" y2="${15 - height(sample.limit)}"/></svg>
      ${pickAt(i) ? '<svg class="ring" viewBox="0 0 100 60" preserveAspectRatio="none"><path d="M22 9C48-3 90 1 97 24 103 47 68 60 38 57 8 54-3 38 6 20 13 6 44 1 72 5"/></svg>' : ""}${note ? `<span class="note"></span>` : ""}</li>`;
  }).join("");
  for (const [at, words] of Object.entries(sample.notes)) sheet.children[at / STEP].querySelector(".note").textContent = words;
  $("#picked").textContent = `${text.picked}${text.colon}${sample.picks.map(([at]) => `${clock(at)} ${reason(at / STEP)}`).join(" / ")}`;
  seek.setAttribute("aria-label", text.seek);
  seek.style.setProperty("--ticks", sample.picks.map(([at]) => `linear-gradient(var(--mark), var(--mark)) calc(3px + (100% - 6px) * ${at / STEP / (FRAMES - 1)}) 50% / 3px 12px no-repeat`).join(","));
  place();
}

/* A note that would run off the right edge is written towards the left instead. --round is a little longer than a ring. */
function place() {
  const { width, height } = sheet.children[0].getBoundingClientRect(); sheet.style.setProperty("--round", Math.ceil(2 * (width + height)));
  for (const note of $$(".note")) { note.classList.remove("flip"); note.classList.toggle("flip", note.getBoundingClientRect().right > innerWidth - 8); }
}

function settle() { run++; sheet.classList.remove("moving"); for (const [at] of sample.picks) sheet.children[at / STEP].classList.add("found"); }

/* The loupe sits above the frame, or below it when the window has no room above. */
function look(i) {
  loupe.hidden = false;
  const frame = sheet.children[i].getBoundingClientRect(), area = $(".contact").getBoundingClientRect(), { offsetWidth: width, offsetHeight: height } = loupe;
  loupe.style.left = `${Math.max(12, Math.min(area.width - width - 12, frame.left + frame.width / 2 - area.left - width / 2))}px`;
  loupe.style.top = `${(frame.top > height + 20 ? frame.top - height - 12 : frame.bottom + 12) - area.top}px`;
}

function scan() {
  loupe.hidden = true;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { settle(); show(39); return; }
  const mine = ++run, start = performance.now(); let done = 0;
  for (const frame of sheet.children) frame.classList.remove("found");
  sheet.classList.add("moving");
  requestAnimationFrame(function step(now) {
    if (mine !== run) return;
    const i = Math.min(FRAMES - 1, Math.max(0, Math.floor((now - start) / 80)));
    for (; done <= i; done++) if (pickAt(done)) sheet.children[done].classList.add("found");
    show(i);
    if (i < FRAMES - 1) requestAnimationFrame(step);
  });
}

async function speak(language, keep = true) {
  root.lang = language; text = words[language]; document.title = text.title;
  for (const button of $$("[data-lang]")) button.setAttribute("aria-pressed", button.dataset.lang === language);
  if (keep) try { localStorage.setItem("language", language); } catch {}
  const answer = await fetch(`sample/${language}.json`);
  if (!answer.ok) throw new Error(`sample/${language}.json: ${answer.status}`);
  const next = await answer.json();
  if (root.lang !== language) return;
  const at = sample ? Number(seek.value) : 0; sample = next; build(); show(at);
  (window.requestIdleCallback || setTimeout)(() => sample.slides.forEach((from) => { new Image().src = `sample/${language}-${String(from).padStart(3, "0")}.webp`; }));
}

for (const button of $$("[data-lang]")) button.addEventListener("click", () => speak(button.dataset.lang).then(settle));
$("#again").addEventListener("click", scan);
seek.addEventListener("input", () => { settle(); show(Number(seek.value)); });
for (const kind of ["pointermove", "pointerdown"]) sheet.addEventListener(kind, (event) => {
  if (event.target.hasPointerCapture?.(event.pointerId)) event.target.releasePointerCapture(event.pointerId);   // Lets a finger slide from frame to frame.
  const frame = event.target.closest("li"); if (!sample || !frame) return;
  const i = [...sheet.children].indexOf(frame); if (i === Number(seek.value) && !loupe.hidden) return;
  settle(); show(i); look(i);
});
sheet.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse") loupe.hidden = true; });
sheet.addEventListener("pointercancel", () => { loupe.hidden = true; });
document.addEventListener("pointerdown", (event) => { if (!sheet.contains(event.target)) loupe.hidden = true; });
addEventListener("resize", place);
document.fonts?.ready.then(() => sample && place());

for (const button of $$("[data-answer]")) button.addEventListener("click", () => {
  $("#border").dataset.state = button.dataset.answer;
  for (const other of $$("[data-answer]")) other.setAttribute("aria-pressed", other === button);
});

for (const button of $$("[data-copy]")) button.addEventListener("click", async () => {
  const label = button.querySelector(`.${root.lang}`), before = label.dataset.before ??= label.textContent;
  try { await navigator.clipboard.writeText(button.dataset.copy); label.textContent = text.copied; }
  catch { getSelection().selectAllChildren(button.parentElement.querySelector("code")); label.textContent = text.select; }
  setTimeout(() => { label.textContent = before; }, 1800);
});

speak(root.lang, false).then(() => {
  const seen = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) { seen.disconnect(); scan(); } }, { rootMargin: "0px 0px -8% 0px" });
  seen.observe(sheet);
}).catch((problem) => {
  // Without the sample data the plain picture of the sheet still tells the story.
  console.error(problem);
  sheet.outerHTML = `<img class="plain-sheet" src="sample/sheet-${root.lang}.webp" width="1760" height="891" alt="">`;
  $(".viewer").querySelector("figcaption").remove(); seek.remove(); $("#again").remove();
});
