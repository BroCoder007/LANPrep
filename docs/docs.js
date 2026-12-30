document.documentElement.classList.add("js");
const menu = document.querySelector(".navtoggle");
const contents = document.querySelector("#contents");
const links = Array.from(contents.querySelectorAll("a"));
const search = contents.querySelector("input");
const keys = links.map(a => (a.textContent + " " + document.querySelector(a.hash).textContent).toLowerCase().replace(/\s+/g, " "));
menu.hidden = false;
search.parentElement.hidden = false;
function showMenu(open) {
  menu.setAttribute("aria-expanded", String(open));
  contents.classList.toggle("open", open);
}
menu.addEventListener("click", () => showMenu(!contents.classList.contains("open")));
document.querySelectorAll("a").forEach(link => link.addEventListener("click", () => {
  showMenu(false);
  search.value = "";
  filter();
}));
document.addEventListener("keydown", e => {
  if (e.key === "/" && document.activeElement !== search && !e.altKey && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    if (menu.offsetWidth) showMenu(true);
    search.focus();
  }
  if (e.key === "Escape") {
    if (search.value) {
      search.value = "";
      filter();
    } else if (contents.classList.contains("open")) {
      showMenu(false);
      menu.focus();
    } else search.blur();
  }
  if (e.key === "Enter" && document.activeElement === search) {
    const match = links.find(a => !a.hidden);
    if (match) {
      search.blur();
      match.click();
    }
  }
});
function filter() {
  const terms = search.value.trim().toLowerCase().split(/\s+/);
  links.forEach((a, i) => a.hidden = !terms.every(term => keys[i].includes(term)));
  contents.querySelectorAll("div").forEach(group => group.hidden = !group.querySelector("a:not([hidden])"));
  document.querySelector("#nothing").hidden = links.some(a => !a.hidden);
}
search.addEventListener("input", filter);
function markCurrent() {
  let current = links[0];
  for (const link of links) {
    if (document.querySelector(link.hash).getBoundingClientRect().top < 140) current = link;
  }
  if (window.scrollY + innerHeight >= document.documentElement.scrollHeight - 6) current = links.at(-1);
  if (!current.hasAttribute("aria-current")) {
    contents.querySelector("[aria-current]")?.removeAttribute("aria-current");
    current.setAttribute("aria-current", "location");
    const box = current.getBoundingClientRect();
    if (!search.value && !menu.offsetWidth && (box.bottom > innerHeight || box.top < 74)) {
      contents.scrollTop += box.top - innerHeight / 2;
    }
  }
}
addEventListener("scroll", markCurrent, {passive: true});
addEventListener("resize", () => {
  if (!menu.offsetWidth) showMenu(false);
  markCurrent();
});
markCurrent();
document.querySelectorAll("pre code").forEach(code => {
  const source = code.textContent;
  const copy = document.createElement("button");
  copy.textContent = "Copy";
  copy.setAttribute("aria-live","polite");
  code.before(copy);
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(source);
      copy.textContent = "Copied";
    } catch {
      const range = new Range();
      range.selectNodeContents(code);
      getSelection().removeAllRanges();
      getSelection().addRange(range);
      copy.textContent = "Selected";
    }
    setTimeout(() => copy.textContent = "Copy", 1800);
  });
  if (/^(format|network):/.test(source)) {
    code.replaceChildren();
    source.split(/(\b[a-z_]+:)/g).forEach((text, i) => {
      if (i % 2 === 0) code.append(text);
      else {
        const key = document.createElement("b");
        key.textContent = text;
        code.append(key);
      }
    });
  }
});
