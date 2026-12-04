/* 도전자용 AI 상담 */
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const msgs = $("#msgs");
const body = $("#chatBody");
const inp = $("#inp");
const sendBtn = $("#send");
let cfg = { contact: "" };

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", ...opts };
  if (o.json !== undefined) {
    o.method = o.method || "POST";
    o.headers = { "Content-Type": "application/json" };
    o.body = JSON.stringify(o.json);
    delete o.json;
  }
  const r = await fetch(path, o);
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) {
    const err = new Error(j.detail || "잠시 후 다시 시도해 주세요.");
    err.status = r.status;
    throw err;
  }
  return j;
}

function scrollEnd() { body.scrollTop = body.scrollHeight; }

/* ------------------------------------------------------------ 본인 확인 */
function showAuth(msg = "") {
  $("#chatView").classList.add("hidden");
  $("#authView").classList.remove("hidden");
  $("#authMsg").textContent = msg;
  setTimeout(() => $("#f_name").focus(), 50);
}

async function doAuth() {
  const name = $("#f_name").value.trim();
  const nickname = $("#f_nick").value.trim();
  const phone = $("#f_phone").value.trim();
  if (!name || !nickname || !phone) {
    $("#authMsg").textContent = "성명·닉네임·전화번호를 모두 입력해 주세요.";
    return;
  }
  const btn = $("#authBtn");
  btn.disabled = true;
  $("#authMsg").textContent = "확인 중…";
  try {
    await api("/api/auth", { json: { name, nickname, phone } });
    $("#authMsg").textContent = "";
    await startChat();
  } catch (e) {
    $("#authMsg").textContent = e.message;
  } finally {
    btn.disabled = false;
  }
}
$("#authBtn").onclick = doAuth;
["#f_name", "#f_nick", "#f_phone"].forEach((s) => $(s).addEventListener("keydown", (e) => e.key === "Enter" && !e.isComposing && doAuth()));
$("#f_phone").addEventListener("input", (e) => {
  const d = e.target.value.replace(/\D/g, "").slice(0, 11);
  e.target.value = d.length > 7 ? `${d.slice(0, 3)}-${d.slice(3, d.length - 4)}-${d.slice(-4)}` : d.length > 3 ? `${d.slice(0, 3)}-${d.slice(3)}` : d;
});

/* ------------------------------------------------------------ 상담 화면 */
async function startChat() {
  const me = await api("/api/me");
  $("#authView").classList.add("hidden");
  $("#chatView").classList.remove("hidden");
  $("#who").textContent = `${me.name}(${me.nickname}) 님${me.test ? " · 테스트 계정" : ""}`;
  cfg.contact = me.contact;

  const items = me.items
    .map(
      (i) => `
      <div class="ditem">
        <div class="row">
          <div class="grow">
            <div class="title">${i.번호}. ${esc(i.항목 || "항목")}</div>
            <div class="meta">${esc(i.사용일 || "")}${i.사유 ? " · " + esc(i.사유) : ""}</div>
          </div>
          <b class="amt">${esc(i.금액)}</b>
        </div>
        <button class="btn sub sm why" data-n="${i.번호}" data-name="${esc(i.항목 || "")}"><span class="emoji">❓</span>왜 불인정인가요?</button>
      </div>`
    )
    .join("");
  $("#myCard").innerHTML = me.count
    ? `<h2><span class="emoji">🧾</span>내 불인정 내역 <span class="right">${me.count}건 · <b>${esc(me.total)}</b></span></h2>
       <div class="list">${items}</div>
       <p class="muted small">${esc(me.welcome)}</p>`
    : `<h2><span class="emoji">✅</span>불인정 내역이 없습니다</h2><p class="muted">사용 기준이 궁금하면 질문해 주세요.</p>`;
  $("#myCard").querySelectorAll(".why").forEach((b) =>
    (b.onclick = () => send(`${b.dataset.n}번 ${b.dataset.name} 항목은 왜 불인정인가요? 가이드 조문을 근거로 차근차근 설명해 주세요.`))
  );

  msgs.innerHTML = "";
  for (const m of me.history || []) {
    if (m.role === "user") addUser(m.text);
    else addAnswer(m.answer, true);
  }
  scrollEnd();
}

function addUser(text) {
  const d = document.createElement("div");
  d.className = "bubble user";
  d.textContent = text;
  msgs.appendChild(d);
  scrollEnd();
}

function addAnswer(a, atStart = false) {
  const d = document.createElement("div");
  d.className = "answer";
  let h = "";
  if (a.intro) h += `<p class="intro">${esc(a.intro)}</p>`;
  if (a.citations && a.citations.length) {
    h += `<div class="sec-label"><span class="emoji">📘</span>가이드 조문(원문)</div>`;
    h += a.citations
      .map((c) => `<blockquote class="cite"><div class="src">${esc(c.source)}</div><div class="txt">${esc(c.text)}</div></blockquote>`)
      .join("");
  }
  if (a.steps && a.steps.length) {
    h += `<div class="sec-label"><span class="emoji">🪜</span>차근차근 설명</div><ol class="steps">${a.steps
      .map((s) => `<li>${esc(s.replace(/^\s*(\d+[.)]|[①-⑳])\s*/, ""))}</li>`)
      .join("")}</ol>`;
  }
  if (a.conclusion) h += `<div class="concl"><span class="emoji">📌</span>${esc(a.conclusion)}</div>`;
  if (a.next_action) h += `<div class="next"><b>다음에 할 일</b><br>${esc(a.next_action)}</div>`;
  if (a.needs_staff) h += `<div class="staff"><span class="emoji">☎️</span>담당자 문의: ${esc(a.contact || cfg.contact)}</div>`;
  if (a.mode === "guide" && h) h += `<div class="auto-note">가이드 원문과 담당자 검토 내용을 찾아 보여 드리는 자동 안내입니다.</div>`;
  d.innerHTML = h || `<p class="intro">답변을 만들지 못했습니다. 다시 질문해 주세요.</p>`;
  msgs.appendChild(d);
  if (atStart) scrollEnd();
  else body.scrollTop = Math.max(0, d.offsetTop - 70); // 새 답변은 첫 줄부터 보이게
}

function typing() {
  const d = document.createElement("div");
  d.className = "answer typing";
  d.innerHTML = '<span></span><span></span><span></span><em>가이드를 확인하고 있어요</em>';
  msgs.appendChild(d);
  scrollEnd();
  return d;
}

async function send(text) {
  text = (text || inp.value).trim();
  if (!text || sendBtn.disabled) return;
  inp.value = "";
  addUser(text);
  sendBtn.disabled = true;
  const t = typing();
  try {
    const r = await api("/api/chat", { json: { message: text } });
    t.remove();
    addAnswer(r.answer);
  } catch (e) {
    t.remove();
    if (e.status === 401) return showAuth("다시 본인 확인을 해 주세요.");
    addAnswer({ intro: e.message, needs_staff: e.status === 503 });
  } finally {
    sendBtn.disabled = false;
  }
}
sendBtn.onclick = () => send();
inp.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    send();
  }
});
document.querySelectorAll("#quick button").forEach((b) => (b.onclick = () => send(b.textContent)));
$("#logoutBtn").onclick = async () => {
  try { await api("/api/logout", { method: "POST" }); } catch (e) {}
  ["#f_name", "#f_nick", "#f_phone"].forEach((s) => ($(s).value = ""));
  showAuth("상담을 마쳤습니다.");
};

/* ------------------------------------------------------------ 시작 */
(async () => {
  try {
    const c = await api("/api/public-config");
    cfg = c;
    const title = c.mode === "guide" ? `${c.program_name} 불인정 안내` : `${c.program_name} AI 상담`;
    $("#authTitle").textContent = title;
    $("#chatTitle").textContent = title;
    document.title = `${title} — ${c.org_name}`;
    $("#authContact").textContent = c.contact ? `문의: ${c.contact}` : "";
    if (!c.enabled) {
      showAuth("지금은 AI 상담을 운영하지 않습니다.");
      $("#authBtn").disabled = true;
      return;
    }
  } catch (e) {}
  try {
    await startChat();
  } catch (e) {
    showAuth();
  }
})();
