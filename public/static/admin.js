/* AI 상담 관리자 페이지 */
const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
let current = "home";

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, ms = 2600) {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", ...opts };
  if (o.json !== undefined) {
    o.method = o.method || "POST";
    o.headers = { "Content-Type": "application/json" };
    o.body = JSON.stringify(o.json);
    delete o.json;
  }
  const r = await fetch(path, o);
  if (r.status === 401) {
    showLogin();
    throw new Error("로그인 필요");
  }
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return r.json();
}

/* ------------------------------------------------------------ 로그인 */
function showLogin() {
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  setTimeout(() => $("#pw").focus(), 50);
}
async function doLogin() {
  try {
    await api("/api/admin/login", { json: { password: $("#pw").value } });
    $("#login").classList.add("hidden");
    $("#app").classList.remove("hidden");
    go("home");
  } catch (e) {
    toast("비밀번호가 맞지 않습니다");
  }
}
$("#loginBtn").onclick = doLogin;
$("#pw").addEventListener("keydown", (e) => e.key === "Enter" && doLogin());

/* ------------------------------------------------------------ 탭 */
const TITLES = {
  home: ["홈", "AI 상담 현황"],
  data: ["자료", "가이드와 불인정 내역 올리기"],
  convs: ["상담 기록", "도전자별 질문과 AI 답변"],
  unans: ["답변 못한 질문", "가이드에서 근거를 못 찾은 질문 — 자료 보완에 활용"],
  settings: ["설정", "안내 문구·공지·연락처"],
};
document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => go(b.dataset.tab)));
$("#refreshBtn").onclick = () => go(current);
window.addEventListener("hashchange", () => {
  const t = location.hash.slice(1);
  if (TITLES[t] && t !== current) go(t);
});

async function go(tab) {
  current = tab;
  if (location.hash.slice(1) !== tab) history.replaceState(null, "", "#" + tab);
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("#viewTitle").textContent = TITLES[tab][0];
  $("#viewSub").textContent = TITLES[tab][1];
  view.innerHTML = '<div class="empty">불러오는 중…</div>';
  try {
    await { home, data, convs, unans, settings: settingsView }[tab]();
  } catch (e) {
    if (e.message !== "로그인 필요") view.innerHTML = `<div class="card">오류: ${esc(e.message)}</div>`;
  }
  updateBadge();
}

async function updateBadge() {
  try {
    const o = await api("/api/admin/overview");
    const b = $("#unBadge");
    b.textContent = o.unanswered;
    b.classList.toggle("hidden", !o.unanswered);
  } catch (e) {}
}

/* ------------------------------------------------------------ 홈 */
async function home() {
  const [o, checks, s] = await Promise.all([api("/api/admin/overview"), api("/api/admin/doctor"), api("/api/admin/settings")]);
  view.innerHTML = `
    <div class="power ${o.chatbot_enabled ? "on" : ""}">
      <span class="big emoji">${o.chatbot_enabled ? "🤖" : "😴"}</span>
      <div class="grow">
        <div class="t">AI 상담 ${o.chatbot_enabled ? "운영 중" : "중지"}</div>
        <div class="muted">${o.chatbot_enabled ? "도전자가 접속해 질문할 수 있습니다" : "접속해도 상담을 시작할 수 없습니다"}</div>
      </div>
      <label class="switch"><input type="checkbox" id="onToggle" ${o.chatbot_enabled ? "checked" : ""}><span></span></label>
    </div>
    <div class="card">
      <div class="stats">
        <div class="stat"><div class="n">${o.logins_today}</div><div class="l">오늘 접속</div></div>
        <div class="stat"><div class="n">${o.questions_today}</div><div class="l">오늘 질문</div></div>
        <div class="stat ${o.unanswered ? "alert" : ""}"><div class="n">${o.unanswered}</div><div class="l">답변 못함</div></div>
      </div>
      ${o.auth_fail_today ? `<p class="muted" style="margin:10px 0 0">오늘 본인 확인 실패 ${o.auth_fail_today}회</p>` : ""}
    </div>
    <div class="card">
      <h2><span class="emoji">🔗</span>도전자 접속 주소</h2>
      <div class="row"><input class="input grow" readonly value="${esc(s.chat_url)}"><button class="btn gray sm copy" data-v="${esc(s.chat_url)}">복사</button></div>
      <p class="help">통보 문자·메일에 이 주소를 넣어 주세요.</p>
    </div>
    <div class="card">
      <h2><span class="emoji">${checks.every((c) => c.ok) ? "✅" : "🧰"}</span>준비 상태</h2>
      ${checks.map((c) => `<div class="check"><span class="emoji">${c.ok ? "✅" : "⚠️"}</span><div><b>${esc(c.name)}</b><div class="muted">${esc(c.detail || "")}</div></div></div>`).join("")}
    </div>`;
  $("#onToggle").onchange = async (e) => {
    await api("/api/admin/settings", { json: { chatbot_enabled: e.target.checked } });
    toast(e.target.checked ? "AI 상담을 켰습니다" : "AI 상담을 멈췄습니다");
    home();
  };
  bindCopy();
}

function bindCopy() {
  view.querySelectorAll(".copy").forEach((b) => (b.onclick = async () => {
    try { await navigator.clipboard.writeText(b.dataset.v); toast("복사했습니다"); } catch (e) { toast("복사 실패 — 직접 선택해 주세요"); }
  }));
}

/* ------------------------------------------------------------ 자료 */
async function data() {
  const [docs, ov] = await Promise.all([api("/api/admin/kb"), api("/api/admin/overview")]);
  const m = ov.mentees;
  view.innerHTML = `
    <div class="card">
      <h2><span class="emoji">📘</span>가이드·FAQ</h2>
      <div class="drop" id="kbDrop"><span class="emoji">📤</span>눌러서 파일 선택 또는 끌어다 놓기<div class="help">PDF · HWPX · DOCX · XLSX · CSV · TXT (여러 개 가능)<br>AI는 여기 올린 원문 조문만 인용합니다</div></div>
      <input type="file" id="kbFile" multiple class="hidden" accept=".pdf,.hwpx,.docx,.xlsx,.csv,.txt,.md">
      <div class="list" style="margin-top:12px">
        ${docs.length ? docs.map((d) => `
          <div class="item row"><span class="emoji">📄</span><div class="grow"><div class="title">${esc(d.filename)}</div>
          <div class="meta">${esc(d.uploaded_at)} · ${d.chunk_count}조각 · 근거 번호 p${esc(d.id)}-…</div></div>
          <button class="btn red sm del" data-id="${d.id}">삭제</button></div>`).join("")
          : '<div class="muted">아직 올린 가이드가 없습니다 — 가이드가 없으면 AI는 설명하지 않고 담당자 문의로 안내합니다</div>'}
      </div>
    </div>
    <div class="card">
      <h2><span class="emoji">🔍</span>조문 찾기 시험</h2>
      <div class="row"><input id="kbQ" class="input grow" placeholder="예: 노트북 구입"><button class="btn sm" id="kbGo">찾기</button></div>
      <div id="kbRes" style="margin-top:10px"></div>
    </div>
    <div class="card">
      <h2><span class="emoji">🧾</span>불인정 내역 명단 <span class="right muted">${m.people}명 · ${m.items}건 · ${esc(m.total)}</span></h2>
      <div class="drop" id="mDrop"><span class="emoji">📥</span>불인정 내역 엑셀(XLSX)·CSV 올리기<div class="help">올리면 기존 명단을 새 파일로 바꿉니다<br>필수: 성명 · 닉네임 · 전화번호 · 불인정금액 / 권장: 불인정항목 · 사용일 · 불인정사유 · 근거조문</div></div>
      <input type="file" id="mFile" class="hidden" accept=".xlsx,.csv">
      <div class="row" style="margin-top:10px"><a class="btn gray sm" href="/api/admin/templates/disallowance.xlsx"><span class="emoji">⬇️</span>양식 내려받기</a></div>
      <div id="mInfo"></div>
      <div class="row" style="margin-top:12px"><input id="mQ" class="input grow" placeholder="성명·닉네임으로 찾기"><button class="btn sm" id="mGo">찾기</button></div>
      <div class="list" id="mList" style="margin-top:8px"></div>
    </div>
    <div class="card" id="testCard"></div>`;
  testCard();

  setupDrop($("#kbDrop"), $("#kbFile"), async (files) => {
    const fd = new FormData();
    [...files].forEach((f) => fd.append("files", f));
    toast("가이드를 읽는 중…");
    const res = await api("/api/admin/kb/upload", { method: "POST", body: fd });
    const bad = res.filter((r) => !r.ok);
    toast(bad.length ? `실패: ${bad.map((b) => b.filename + " — " + b.error).join(", ")}` : `${res.length}개 파일 반영 완료`, 4000);
    data();
  });
  view.querySelectorAll(".del").forEach((b) => (b.onclick = async () => {
    if (!confirm("이 자료를 지울까요?")) return;
    await api(`/api/admin/kb/${b.dataset.id}`, { method: "DELETE" });
    data();
  }));
  const kbSearch = async () => {
    const hits = await api("/api/admin/kb/search", { json: { query: $("#kbQ").value } });
    $("#kbRes").innerHTML = hits.length
      ? hits.map((h) => `<blockquote class="cite"><div class="src">${esc(h.출처)} · 일치도 ${h.점수}</div><div class="txt">${esc(h.내용)}</div></blockquote>`).join("")
      : '<div class="muted">찾은 조문 없음</div>';
  };
  $("#kbGo").onclick = kbSearch;
  $("#kbQ").addEventListener("keydown", (e) => e.key === "Enter" && kbSearch());

  setupDrop($("#mDrop"), $("#mFile"), async (files) => {
    const fd = new FormData();
    fd.append("file", files[0]);
    fd.append("replace", "1");
    try {
      const r = await api("/api/admin/mentees/upload", { method: "POST", body: fd });
      let msg = `${r.people}명 · ${r.items}건 반영 완료`;
      if (r.not_found && r.not_found.length) msg += ` — ${r.not_found.join("·")} 열을 찾지 못했습니다`;
      if (r.missing_auth && r.missing_auth.length) msg += ` — 닉네임·전화번호가 빠진 ${r.missing_auth.length}명(${r.missing_auth.slice(0, 5).join(", ")}${r.missing_auth.length > 5 ? " 등" : ""})은 접속할 수 없습니다`;
      toast(msg, 6000);
    } catch (e) { toast("올리기 실패: " + e.message, 5000); }
    data();
  });
  const mSearch = async () => {
    const rows = await api(`/api/admin/mentees?q=${encodeURIComponent($("#mQ").value)}`);
    $("#mList").innerHTML = rows.length
      ? rows.map((r) => `<div class="item click row" data-id="${r.id}"><div class="grow"><div class="title">${esc(r.name)} <span class="muted">${esc(r.nickname || "닉네임 없음")}</span> ${r.test ? '<span class="chip orange">테스트</span>' : ""}</div><div class="meta">${esc(r.phone || "전화번호 없음")} · ${r.items}건 ${r.missing_auth ? '<span class="chip red">접속 불가</span>' : ""}</div></div><b>${esc(r.total)}</b></div>`).join("")
      : '<div class="muted">해당 도전자 없음</div>';
    $("#mList").querySelectorAll("[data-id]").forEach((el) => (el.onclick = () => openMentee(el.dataset.id)));
  };
  $("#mGo").onclick = mSearch;
  $("#mQ").addEventListener("keydown", (e) => e.key === "Enter" && mSearch());
  mSearch();
  importInfo();
}

async function importInfo() {
  const r = await api("/api/admin/mentees/last-import");
  if (!r.filename) return;
  const cols = ["성명", "닉네임", "전화번호", "불인정항목", "불인정금액", "불인정사유", "근거조문"]
    .map((k) => `<div class="row" style="margin-top:4px"><span class="muted" style="width:76px">${k}</span><span>${r.columns[k] ? `<b>${esc(r.columns[k])}</b> 열` : '<span class="chip red">못 찾음</span>'}</span></div>`).join("");
  $("#mInfo").innerHTML = `
    <div class="check" style="margin-top:12px"><span class="emoji">${r.missing_auth ? "⚠️" : "✅"}</span><div class="grow">
      <b>최근 올린 파일</b> <span class="muted">${esc(r.filename)} · ${esc(r.at)}</span>
      <div class="muted">${r.people}명 · ${r.items}건${r.missing_auth ? ` — <b style="color:var(--red)">닉네임·전화번호가 없는 ${r.missing_auth}명은 접속할 수 없습니다</b>` : ""}</div>
      <div style="margin-top:6px">${cols}</div>
    </div></div>`;
}

async function testCard() {
  const t = await api("/api/admin/test-account");
  const chatUrl = location.origin + "/";
  const field = (label, v) => `<div class="row" style="margin-top:6px"><span class="muted" style="width:64px">${label}</span><input class="input grow" readonly value="${esc(v)}"><button class="btn gray sm copy" data-v="${esc(v)}">복사</button></div>`;
  $("#testCard").innerHTML = `
    <h2><span class="emoji">🧪</span>테스트 도전자 <span class="right">${t.exists ? '<span class="chip green">사용 가능</span>' : '<span class="chip">없음</span>'}</span></h2>
    <p class="muted" style="margin-top:0">가상 불인정 3건(노트북·유흥주점·증빙 미제출)이 들어 있는 시험용 계정입니다. 명단을 새로 올려도 지워지지 않고, 오늘 접속·질문 수에는 세지 않습니다.</p>
    ${field("성명", t.name)}${field("닉네임", t.nickname)}${field("전화번호", t.phone)}
    <div class="row wrap-row" style="margin-top:12px">
      ${t.exists
        ? `<a class="btn sm" href="${esc(chatUrl)}" target="_blank" rel="noopener"><span class="emoji">💬</span>도전자 화면 열기</a>
           <button class="btn gray sm" id="tReset">처음 내역으로 되돌리기</button>
           <button class="btn red sm" id="tDel">테스트 계정 지우기</button>`
        : `<button class="btn sm" id="tMake"><span class="emoji">🧪</span>테스트 계정 만들기</button>`}
    </div>`;
  bindCopy();
  const make = async () => { await api("/api/admin/test-account", { method: "POST" }); toast("테스트 계정을 준비했습니다"); data(); };
  if ($("#tMake")) $("#tMake").onclick = make;
  if ($("#tReset")) $("#tReset").onclick = make;
  if ($("#tDel")) $("#tDel").onclick = async () => {
    if (!confirm("테스트 계정을 지울까요? 상담 기록은 남습니다.")) return;
    await api("/api/admin/test-account", { method: "DELETE" });
    toast("테스트 계정을 지웠습니다");
    data();
  };
}

function setupDrop(drop, input, onFiles) {
  drop.onclick = () => input.click();
  input.onchange = () => input.files.length && onFiles(input.files);
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); e.dataTransfer.files.length && onFiles(e.dataTransfer.files); });
}

async function openMentee(id) {
  const d = await api(`/api/admin/mentees/${id}`);
  openSheet(`<div class="card"><h2><span class="emoji">🧾</span>${esc(d.성함)} <span class="muted">${esc(d.닉네임 || "")}</span><span class="right"><b>${esc(d.불인정_합계)}</b></span></h2>
    ${d.내역.map((i) => `<div class="item"><div class="title">${i.번호}. ${esc(i.항목 || "-")} · ${esc(i.금액)}</div><div class="meta">${esc(i.사용일 || "")} ${i.근거 ? "· " + esc(i.근거) : ""}</div><div class="summary">${esc(i.사유 || "")}</div></div>`).join("") || '<div class="muted">불인정 내역 없음</div>'}
    </div>`);
}

/* ------------------------------------------------------------ 상담 기록 */
async function convs() {
  view.innerHTML = `<div class="row" style="margin-bottom:10px"><input id="cQ" class="input grow" placeholder="성명·닉네임·질문 내용으로 찾기"><button class="btn sm" id="cGo">찾기</button></div><div class="card"><div class="list" id="cList"></div></div>`;
  const load = async () => {
    const rows = await api(`/api/admin/conversations?q=${encodeURIComponent($("#cQ").value)}`);
    $("#cList").innerHTML = rows.length
      ? rows.map((r) => `
        <div class="item click" data-id="${r.id}">
          <div class="title">${esc(r.name || "-")} <span class="muted">${esc(r.nickname || "")}</span>
            ${r.test ? '<span class="chip orange">테스트</span> ' : ""}<span class="chip blue">질문 ${r.turns}</span> ${r.unanswered ? `<span class="chip red">답변 못함 ${r.unanswered}</span>` : ""}</div>
          <div class="meta">${esc(r.last_at)}</div>
          <div class="summary">${esc(r.first_question)}</div>
        </div>`).join("")
      : '<div class="empty"><span class="emoji">📭</span>아직 상담 기록이 없습니다</div>';
    $("#cList").querySelectorAll("[data-id]").forEach((el) => (el.onclick = () => openConv(el.dataset.id)));
  };
  $("#cGo").onclick = load;
  $("#cQ").addEventListener("keydown", (e) => e.key === "Enter" && load());
  await load();
}

function renderAnswer(a) {
  let h = "";
  if (a.intro) h += `<p class="intro">${esc(a.intro)}</p>`;
  (a.citations || []).forEach((c) => {
    h += `<blockquote class="cite"><div class="src">${esc(c.source)}${c.exact ? "" : " · 원문으로 바꿔 표시"}</div><div class="txt">${esc(c.text)}</div></blockquote>`;
  });
  if (a.steps && a.steps.length) h += `<ol class="steps">${a.steps.map((s) => `<li>${esc(s.replace(/^\s*(\d+[.)]|[①-⑳])\s*/, ""))}</li>`).join("")}</ol>`;
  if (a.conclusion) h += `<div class="concl">${esc(a.conclusion)}</div>`;
  if (a.next_action) h += `<div class="next">${esc(a.next_action)}</div>`;
  if (a.needs_staff) h += `<div class="staff"><span class="emoji">🙋</span>담당자 확인 필요로 안내함</div>`;
  return h;
}

async function openConv(id) {
  const r = await api(`/api/admin/conversations/${id}`);
  const body = r.messages
    .map((m) => (m.role === "user"
      ? `<div class="bubble user">${esc(m.text)}<span class="at">${esc((m.at || "").slice(11))}</span></div>`
      : `<div class="answer">${renderAnswer(m.answer || {})}</div>`))
    .join("");
  openSheet(`<div class="card"><h2><span class="emoji">💬</span>${esc(r.name || "-")} <span class="muted">${esc(r.nickname || "")}</span><span class="right muted">${esc(r.started_at)}</span></h2>
    <div class="bubbles">${body || '<div class="muted">대화 없음</div>'}</div></div>`);
}

/* ------------------------------------------------------------ 답변 못한 질문 */
async function unans() {
  const rows = await api("/api/admin/unanswered");
  view.innerHTML = `<div class="card">
    <p class="muted" style="margin-top:0">자주 나오는 질문은 가이드·FAQ에 보완하거나, 설정의 '담당자 공지'에 답을 적어 두면 AI가 근거로 인용합니다.</p>
    <div class="list">${rows.length
      ? rows.map((r) => `<div class="item click" data-id="${r.conv_id}"><div class="title">${esc(r.question)}</div><div class="meta">${esc(r.at)} · ${esc(r.name || "-")}(${esc(r.nickname || "")}) ${r.test ? '<span class="chip orange">테스트</span>' : ""}</div></div>`).join("")
      : '<div class="empty"><span class="emoji">🎉</span>답변 못한 질문이 없습니다</div>'}</div></div>`;
  view.querySelectorAll("[data-id]").forEach((el) => (el.onclick = () => openConv(el.dataset.id)));
}

/* ------------------------------------------------------------ 설정 */
async function settingsView() {
  const s = await api("/api/admin/settings");
  view.innerHTML = `
    <div class="card">
      <h2><span class="emoji">🎛️</span>운영</h2>
      <div class="row"><div class="grow"><b>상담 운영</b><div class="muted">끄면 도전자가 상담을 시작할 수 없음</div></div><label class="switch"><input type="checkbox" id="s_on" ${s.chatbot_enabled ? "checked" : ""}><span></span></label></div>
    </div>
    <div class="card">
      <h2><span class="emoji">💬</span>답변 방식 <span class="right">${s.uses_ai ? '<span class="chip blue">지금: AI 설명</span>' : '<span class="chip green">지금: 가이드 조문 안내</span>'}</span></h2>
      <label class="check" style="cursor:pointer"><input type="radio" name="s_mode" value="guide" ${s.answer_mode === "guide" ? "checked" : ""}>
        <div class="grow"><b>가이드 조문 안내(AI 없음 · 비용 없음)</b><div class="muted">명단에 적힌 불인정 사유·근거와 가이드 원문을 찾아 정해진 틀로 안내합니다. 자유 질문에는 관련 조문 원문을 보여 줍니다.</div></div></label>
      <label class="check" style="cursor:pointer;margin-top:6px"><input type="radio" name="s_mode" value="auto" ${s.answer_mode !== "guide" ? "checked" : ""}>
        <div class="grow"><b>자동</b><div class="muted">OpenAI 키가 있으면 AI가 설명하고, 키가 없거나 한도 초과 등으로 막히면 가이드 조문 안내로 답합니다.</div></div></label>
    </div>
    <div class="card">
      <h2><span class="emoji">🔑</span>OpenAI API 키(선택)</h2>
      <div class="muted" style="margin-bottom:8px">${s.openai_key_set ? `저장됨: ${esc(s.openai_key_hint)}` : "없음 — AI 없이 가이드 조문 안내로 답합니다"}</div>
      <div class="row"><input id="s_key" class="input grow" type="password" placeholder="sk-로 시작하는 키 붙여넣기" autocomplete="off"><button class="btn sm" id="keyBtn">저장</button></div>
      <div class="help">platform.openai.com → API keys에서 만든 키. 저장하면 바로 연결을 확인합니다(키는 화면에 다시 보여 주지 않음).</div>
    </div>
    <div class="card">
      <h2><span class="emoji">📢</span>담당자 공지(답변에 원문 그대로 인용)</h2>
      <div class="field"><textarea id="s_notice" class="input" style="min-height:150px" placeholder="예) 소명서 제출 기한: 2026년 12월 20일(일)까지&#10;제출 방법: 소명서와 증빙자료를 메일로 제출&#10;문의: 기술사업팀">${esc(s.notice)}</textarea>
      <div class="help">가이드에 없는 소명 기한·제출 방법 등을 적어 두면, 답변의 '다음에 할 일'과 소명 질문에 '담당자 공지'로 그대로 보여 줍니다.</div></div>
    </div>
    <div class="card">
      <h2><span class="emoji">🗣️</span>화면 문구</h2>
      <div class="field"><label>상담 첫 안내</label><textarea id="s_welcome" class="input">${esc(s.welcome)}</textarea></div>
      <div class="field"><label>담당자 연락처(답변 못할 때 표시)</label><input id="s_contact" class="input" value="${esc(s.contact)}"></div>
      <div class="row wrap-row">
        <div class="field grow"><label>기관명</label><input id="s_org" class="input" value="${esc(s.org_name)}"></div>
        <div class="field grow"><label>사업명</label><input id="s_program" class="input" value="${esc(s.program_name)}"></div>
      </div>
    </div>
    <div class="card">
      <h2><span class="emoji">💡</span>아이디어 진단 <span class="right">${s.idea_key_set ? '<span class="chip blue">AI 사용 중</span>' : '<span class="chip orange">키 없음</span>'}</span></h2>
      <div class="row"><div class="grow"><b>AI 진단 운영</b><div class="muted">방문자는 로그인하지 않으며, 비용은 아래 키로만 나감 · 모델 ${esc(s.idea_model)}</div></div><label class="switch"><input type="checkbox" id="i_on" ${s.idea_enabled ? "checked" : ""}><span></span></label></div>
      <div class="field"><label>하루 최대 건수(오늘 ${esc(String(s.idea_used_today))}건 사용)</label><input id="i_limit" class="input" type="number" min="0" max="5000" value="${esc(String(s.idea_daily_limit))}"></div>
      <div class="field"><label>아이디어 진단용 OpenAI API 키</label><div class="row"><input id="i_key" class="input grow" type="password" placeholder="sk-로 시작하는 키 붙여넣기" autocomplete="off"><button class="btn sm" id="ideaKeyBtn">저장</button></div>
      <div class="help">챗봇과 따로 쓰는 키라서, 넣어도 챗봇 답변 방식은 바뀌지 않습니다. 운영 여부와 건수는 아래 저장 버튼을 눌러야 적용됩니다.</div></div>
    </div>
    <button class="btn block" id="saveBtn" style="margin-bottom:12px">저장</button>
    <div class="card">
      <h2><span class="emoji">🔗</span>정보</h2>
      <div class="field"><label>도전자 접속 주소</label><div class="row"><input class="input grow" readonly value="${esc(s.chat_url)}"><button class="btn gray sm copy" data-v="${esc(s.chat_url)}">복사</button></div></div>
      <div class="muted">AI 모델: ${esc(s.text_model)}</div>
    </div>
    <div class="card">
      <h2><span class="emoji">🔒</span>관리자 비밀번호 바꾸기</h2>
      <div class="field"><input id="pw_cur" class="input" type="password" placeholder="현재 비밀번호" autocomplete="current-password"></div>
      <div class="field"><input id="pw_new" class="input" type="password" placeholder="새 비밀번호(8자 이상)" autocomplete="new-password"></div>
      <div class="row"><button class="btn sub sm" id="pwBtn">바꾸기</button><button class="btn gray sm" id="logout">로그아웃</button></div>
    </div>`;
  $("#saveBtn").onclick = async () => {
    await api("/api/admin/settings", {
      json: {
        chatbot_enabled: $("#s_on").checked, notice: $("#s_notice").value, welcome: $("#s_welcome").value,
        contact: $("#s_contact").value, org_name: $("#s_org").value, program_name: $("#s_program").value,
        answer_mode: (view.querySelector('input[name="s_mode"]:checked') || {}).value || "auto",
        idea_enabled: $("#i_on").checked, idea_daily_limit: $("#i_limit").value,
      },
    });
    toast("저장했습니다 — 다음 질문부터 적용");
    settingsView();
  };
  bindCopy();
  $("#logout").onclick = async () => { await api("/api/admin/logout", { method: "POST" }); showLogin(); };
  $("#keyBtn").onclick = async () => {
    const key = $("#s_key").value.trim();
    if (!key) return toast("키를 붙여넣어 주세요");
    try {
      const r = await api("/api/admin/openai-key", { json: { key } });
      toast(r.ok ? `연결 확인 완료 — 사용 모델: ${r.detail}` : `저장했지만 확인 실패: ${r.detail}`, 5000);
      settingsView();
    } catch (e) { toast("저장 실패: " + e.message, 5000); }
  };
  $("#ideaKeyBtn").onclick = async () => {
    const key = $("#i_key").value.trim();
    if (!key) return toast("키를 붙여넣어 주세요");
    try {
      const r = await api("/api/admin/idea-key", { json: { key } });
      toast(r.ok ? `연결 확인 완료 — 사용 모델: ${r.detail}` : `저장했지만 확인 실패: ${r.detail}`, 5000);
      settingsView();
    } catch (e) { toast("저장 실패: " + e.message, 5000); }
  };
  $("#pwBtn").onclick = async () => {
    try {
      await api("/api/admin/password", { json: { current: $("#pw_cur").value, new: $("#pw_new").value } });
      toast("비밀번호를 바꿨습니다");
      $("#pw_cur").value = ""; $("#pw_new").value = "";
    } catch (e) { toast(e.message, 4000); }
  };
}

/* ------------------------------------------------------------ 공통 시트 */
function openSheet(html) {
  $("#sheetBody").innerHTML = `<div class="grab"></div>${html}<button class="btn gray block" id="closeSheet">닫기</button>`;
  $("#sheet").classList.remove("hidden");
  $("#closeSheet").onclick = closeSheet;
}
function closeSheet() { $("#sheet").classList.add("hidden"); }
$("#sheet").addEventListener("click", (e) => e.target.id === "sheet" && closeSheet());

/* ------------------------------------------------------------ 시작 */
(async () => {
  try {
    await api("/api/admin/overview");
    $("#app").classList.remove("hidden");
    const t = location.hash.slice(1);
    go(TITLES[t] ? t : "home");
  } catch (e) {
    showLogin();
  }
  if ("serviceWorker" in navigator) {
    try { navigator.serviceWorker.register("/sw.js"); } catch (e) {}
  }
  setInterval(() => { if (!document.hidden && current === "home") home().catch(() => {}); else updateBadge(); }, 30000);
})();
