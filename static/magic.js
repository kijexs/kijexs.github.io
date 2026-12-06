const $ = (id) => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
const weapons = {
  baguette: "🥖",
  pan: "🍳",
  fish: "🐟",
  banana: "🍌",
  duck: "🦆",
  broom: "🧹",
};
let state,
  previous,
  seq = 0,
  pending = false,
  profileReady = false,
  stopped = false;
let dirty = false,
  pressHeld = false;
let queued = null;
function drain() {
  if (queued) {
    const [action, extra] = queued;
    queued = null;
    act(action, extra);
  }
}

async function request(action, extra = {}) {
  const response = await fetch(
    "/api/arena",
    action
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
          body: JSON.stringify({ action, ...extra }),
        }
      : { cache: "no-store" },
  );
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) stopped = true;
    throw new Error(data.error || "Ошибка сервера");
  }
  return data;
}
function animate(element, name) {
  element.classList.remove(name);
  void element.offsetWidth;
  element.classList.add(name);
}
function preview() {
  $("preview").style.setProperty("--fighter-color", $("color").value);
  $("preview").querySelector(".weapon").textContent =
    weapons[$("weapon").value];
}
function render(data) {
  state = data;
  $("username").textContent = data.user.name;
  $("online").textContent = data.online;
  if (!profileReady) {
    $("color").value = data.user.color;
    $("weapon").value = data.user.weapon;
    profileReady = true;
    preview();
  }
  const m = data.match;
  $("lobby").hidden = !!m || data.searching;
  $("waiting").hidden = !data.searching;
  $("battle").hidden = !m;
  $("leaders").replaceChildren(
    ...data.leaders.map((player) => {
      const row = document.createElement("tr");
      for (const value of [player.name, player.bot_wins, player.human_wins]) {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      }
      return row;
    }),
  );
  if (!m) {
    previous = null;
    return;
  }
  if (!previous || previous.id !== m.id) {
    seq = m.seq;
    for (let i = 0; i < 2; i++)
      $("fighter" + i).classList.remove("defeated", "hurt", "strike");
  }
  seq = Math.max(seq, m.seq);
  for (let side = 0; side < 2; side++) {
    // Собственный персонаж всегда слева.
    const index = side === 0 ? m.you : 1 - m.you;
    const p = m.players[index],
      el = $("fighter" + side);
    el.querySelector(".fighter-name").textContent =
      p.name + (side === 0 ? " · ты" : "");
    el.style.setProperty("--fighter-color", p.color);
    el.querySelector(".weapon").textContent = weapons[p.weapon];
    el.querySelector(".health > div").style.width = m.hp[index] + "%";
    el.querySelector(".health").setAttribute("aria-valuenow", m.hp[index]);
    el.querySelector(".hp").textContent = m.hp[index] + " / 100 HP";
    if (previous?.id === m.id) {
      if (side === 1 && m.hits[index] > previous.hits[index])
        animate(el, "strike");
      if (m.hp[index] < previous.hp[index]) animate(el, "hurt");
    }
    el.classList.toggle(
      "defeated",
      m.status === "done" && m.winner !== null && m.winner !== p.id,
    );
  }
  $("clock").textContent =
    m.status === "countdown"
      ? Math.max(1, Math.ceil(m.countdown))
      : m.status === "active"
        ? Math.ceil(m.remaining) + " с"
        : "✧";
  $("instruction").textContent =
    m.status === "done"
      ? "Дуэль завершена"
      : "Нажимай на пробел как можно быстрее!";
  $("after").hidden = m.status !== "done";
  $("surrender").hidden = m.status === "done";
  const reason = {
    time: "Время вышло.",
    hp: "Здоровье закончилось.",
    disconnect: "Игрок вышел или потерял соединение.",
  };
  $("result").textContent =
    m.status !== "done"
      ? ""
      : (m.winner === null
          ? "Ничья!"
          : m.winner === data.user.id
            ? "Победа!"
            : "Победитель: " +
              m.players.find((p) => p.id === m.winner).name +
              ".") +
        " " +
        reason[m.reason];
  previous = m;
}
function showError(error) {
  $("error").textContent =
    error.message || "Потеряно соединение. Пробуем снова…";
}

// Один запрос одновременно: старый polling не может затереть новое состояние.
async function act(action, extra = {}) {
  if (pending) {
    queued = [action, extra];
    return;
  }
  pending = true;
  for (const id of ["bot", "search", "cancel", "again", "back", "surrender"])
    $(id).disabled = true;
  try {
    if ((action === "bot" || action === "search") && dirty) {
      await request("profile", {
        color: $("color").value,
        weapon: $("weapon").value,
      });
      dirty = false;
    }
    render(await request(action, extra));
    $("error").textContent = "";
  } catch (error) {
    showError(error);
  } finally {
    pending = false;
    for (const id of ["bot", "search", "cancel", "again", "back", "surrender"])
      $(id).disabled = false;
    drain();
  }
}
for (const id of ["bot", "search", "cancel"]) $(id).onclick = () => act(id);
$("surrender").onclick = $("back").onclick = () => act("cancel");
$("again").onclick = () => act(state.match.bot ? "bot" : "search");
for (const id of ["color", "weapon"]) {
  $(id).oninput = () => {
    dirty = true;
    preview();
  };
  $(id).onchange = async () => {
    await act("profile", {
      color: $("color").value,
      weapon: $("weapon").value,
    });
    if (
      state?.user.color === $("color").value &&
      state?.user.weapon === $("weapon").value
    )
      dirty = false;
  };
}
window.addEventListener("keydown", (event) => {
  if (event.code !== "Space" || !state?.match || state.match.status === "done")
    return;
  event.preventDefault();
  if (event.repeat || pressHeld) return;
  pressHeld = true;
  if (state.match.status === "active") {
    seq++;
    animate($("fighter0"), "strike");
  }
});
window.addEventListener("keyup", (event) => {
  if (event.code === "Space") pressHeld = false;
});
window.addEventListener("blur", () => {
  pressHeld = false;
});
// keyup может потеряться при смене вкладки; сам бой продолжает идти на сервере.
async function poll() {
  if (!pending && !stopped) {
    pending = true;
    try {
      const m = state?.match;
      const data =
        m?.status === "active" && seq > m.seq
          ? await request("hit", { match: m.id, seq })
          : await request();
      render(data);
      $("error").textContent = "";
    } catch (error) {
      showError(error);
    } finally {
      pending = false;
      drain();
    }
  }
  if (!stopped) setTimeout(poll, 300);
}
poll();
// Быстрый выход при закрытии вкладки; если запрос потеряется, сработает тайм-аут.
window.addEventListener("pagehide", () => {
  fetch("/api/arena", {
    method: "POST",
    keepalive: true,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify({ action: "leave" }),
  }).catch(() => {});
});
