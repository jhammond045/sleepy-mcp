// Apply a saved choice before the first paint. CSS handles the system default.
const root = document.documentElement;
try {
  const saved = localStorage.getItem("sleepy-mcp-theme");
  if (saved === "light" || saved === "dark") root.dataset.theme = saved;
} catch { /* Private browsing can block storage. */ }

function initTheme(button) {
  const system = matchMedia("(prefers-color-scheme: dark)");
  const current = () => root.dataset.theme || (system.matches ? "dark" : "light");
  const next = () => current() === "dark" ? "light" : "dark";
  function update() {
    button.setAttribute("aria-label", "Switch to " + next() + " mode");
  }
  button.hidden = false;
  button.addEventListener("click", () => {
    root.dataset.theme = next();
    update();
    try { localStorage.setItem("sleepy-mcp-theme", current()); } catch {}
  });
  system.addEventListener("change", update);
  update();
}

function initInstaller(installer) {
  const modes = installer.querySelector(".install-mode");
  const panels = installer.querySelectorAll(".command");
  const feedback = installer.querySelector(".feedback");
  let reset;

  // Include full documentation URLs in plain-text copies and manual selections.
  installer.querySelectorAll(".prompt a").forEach(link => { link.textContent = link.href; });

  function clearFeedback() {
    clearTimeout(reset);
    feedback.textContent = "";
    feedback.classList.remove("visible");
    for (const button of installer.querySelectorAll(".copy.copied")) {
      button.classList.remove("copied");
      button.querySelector("span").textContent = "Copy";
    }
  }

  function showMethod() {
    clearFeedback();
    const selected = modes.querySelector(":checked").value;
    for (const panel of panels) panel.hidden = panel.id !== selected;
  }
  modes.addEventListener("change", showMethod);
  showMethod();
  modes.hidden = false;

  for (const panel of panels) {
    const button = panel.querySelector(".copy");
    const code = panel.querySelector("code");
    const name = panel.id === "agent" ? "Agent prompt" : "Install command";
    button.hidden = false;
    button.addEventListener("click", async () => {
      clearFeedback();
      try {
        await navigator.clipboard.writeText(code.textContent);
        if (panel.hidden) return;
        feedback.textContent = name + " copied.";
        button.classList.add("copied");
        button.querySelector("span").textContent = "Copied";
      } catch {
        if (panel.hidden) return;
        const range = document.createRange();
        range.selectNodeContents(code);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        feedback.textContent = name + " selected. Use your device’s Copy action.";
        feedback.classList.add("visible");
      }
      reset = setTimeout(clearFeedback, 3000);
    });
  }
}

// Keep the ASCII text in sync with assets/logo/frames.txt.
function initCat(button) {
  const cat = document.querySelector("#cat");
  const frames = [
    String.raw`                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`
                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`
                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`,
    String.raw`                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp`
  ];
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let paused = false;
  let timer;
  let index = 0;
  function draw() {
    const lines = frames[index].split("\n");
    const dreams = document.createElement("span");
    const name = document.createElement("span");
    dreams.textContent = lines.slice(0, 3).join("\n");
    name.textContent = lines.at(-1);
    cat.replaceChildren(dreams, "\n" + lines.slice(3, -1).join("\n") + "\n", name);
  }
  function play() {
    clearTimeout(timer);
    button.hidden = reduced.matches;
    if (reduced.matches || paused) index = 0;
    draw();
    if (paused || reduced.matches || document.hidden) return;
    timer = setTimeout(() => {
      index = (index + 1) % frames.length;
      play();
    }, [1200, 600, 500, 190, 240, 180, 500, 800][index]);
  }
  button.addEventListener("click", () => {
    paused = !paused;
    button.setAttribute("aria-label", (paused ? "Play" : "Pause") + " cat animation");
    button.querySelector("path").setAttribute("d", paused ? "M8 5v14l10-7Z" : "M9 6v12m6-12v12");
    play();
  });
  document.addEventListener("visibilitychange", play);
  reduced.addEventListener("change", play);
  play();
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme(document.querySelector(".theme"));
  const installer = document.querySelector(".installer");
  if (installer) {
    initInstaller(installer);
    initCat(document.querySelector(".motion"));
  }
});
