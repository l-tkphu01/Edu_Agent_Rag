import React from "react";
import { NotebookCiteIcon, PlusIcon, SidebarToggleIcon, TrashIcon } from "./Icons";

function isTodaySession(session) {
  const rawTs = session.lastActivityAt || session.updatedAt;
  if (rawTs) {
    const ts = typeof rawTs === "number" ? rawTs : Date.parse(rawTs || "");
    if (Number.isFinite(ts)) {
      const d = new Date(ts);
      const now = new Date();
      return (
        d.getFullYear() === now.getFullYear() &&
        d.getMonth() === now.getMonth() &&
        d.getDate() === now.getDate()
      );
    }
  }
  return session.group !== "past";
}

function renderSessionGroup(items, activeId, onSelectSession, onDeleteSession) {
  return (
    <div className="history-group">
      {items.map((s) => (
        <div key={s.id} className={`hist-row ${s.id === activeId ? "active" : ""}`}>
          <button
            type="button"
            className="hist-item"
            onClick={() => onSelectSession(s.id)}
            title={s.title}
          >
            <span className="hist-title">{s.title}</span>
          </button>
          {onDeleteSession && (
            <button
              type="button"
              className="hist-del-btn"
              onClick={(e) => {
                e.stopPropagation();
                onDeleteSession(s.id);
              }}
              title="Xóa cuộc trò chuyện"
              aria-label={`Xóa ${s.title}`}
            >
              <TrashIcon size={13} />
            </button>
          )}
        </div>
      ))}
    </div>
  );
}

export function Sidebar({
  sessions,
  activeSession,
  docMap = {},
  onSelectSession,
  onDeleteSession,
  onNewChat,
  onOpenCite,
  onToggleCollapse,
  loggedIn,
  user,
  onOpenLogin,
  onLogout,
}) {
  const savedSessions = sessions.filter(
    (s) => (s.messages && s.messages.length > 0) || s.id === activeSession?.id
  );
  const todayList = savedSessions.filter(isTodaySession);
  const pastList = savedSessions.filter((s) => !isTodaySession(s));

  // Khử trùng các điều luật theo nhãn ngắn để danh sách trích dẫn gọn sạch
  const seenLabels = new Set();
  const uniqueContextDocs = [];
  (activeSession?.contextDocs || []).forEach((cid) => {
    const doc = docMap[cid];
    if (!doc) return;
    const dedupeKey = String(doc.shortLabel || doc.locationTag || cid).trim().toLowerCase();
    if (seenLabels.has(dedupeKey)) return;
    seenLabels.add(dedupeKey);
    uniqueContextDocs.push({ cid, doc });
  });

  return (
    <aside className="sidebar" aria-label="Thanh bên lịch sử và điều luật">
      <div className="brand-header">
        <button
          type="button"
          className="brand brand-home-btn"
          onClick={onNewChat}
          title="Về trang chủ — Legal Education"
          aria-label="Về trang chủ Legal Education"
        >
          <img
            src="/logos/legal-education-round-home.svg"
            alt="Logo Legal Education"
            className="brand-logo-round"
          />
          <span className="brand-text">
            <span className="brand-name">Legal Education</span>
            <span className="brand-sub">Luật Giáo dục Việt Nam</span>
          </span>
        </button>

        {onToggleCollapse && (
          <button
            type="button"
            className="side-collapse-btn"
            onClick={onToggleCollapse}
            title="Thu gọn thanh bên"
            aria-label="Thu gọn thanh bên"
          >
            <SidebarToggleIcon size={16} />
          </button>
        )}
      </div>

      <div className="side-action">
        <button type="button" className="btn-new-chat" onClick={onNewChat}>
          <PlusIcon size={15} />
          <span>Cuộc trò chuyện mới</span>
        </button>
      </div>

      <div className="side-scroll">
        <section className="side-section" aria-label="Lịch sử cuộc trò chuyện">
          {todayList.length > 0 && (
            <>
              <h2 className="side-lbl">Hôm nay</h2>
              {renderSessionGroup(todayList, activeSession?.id, onSelectSession, onDeleteSession)}
            </>
          )}

          {pastList.length > 0 && (
            <>
              <h2 className={`side-lbl ${todayList.length > 0 ? "side-lbl-spaced" : ""}`}>
                7 ngày qua
              </h2>
              {renderSessionGroup(pastList, activeSession?.id, onSelectSession, onDeleteSession)}
            </>
          )}

          {todayList.length === 0 && pastList.length === 0 && (
            <div className="history-empty">Chưa có cuộc trò chuyện nào.</div>
          )}
        </section>

        {uniqueContextDocs.length > 0 && (
          <section className="side-section side-cites-section" aria-label="Trích dẫn trong phiên">
            <h2 className="side-lbl">Trích dẫn trong phiên</h2>
            <div className="ctx-list">
              {uniqueContextDocs.map(({ cid, doc }) => (
                <button
                  type="button"
                  key={cid}
                  className="ctx-row-btn"
                  onClick={() => onOpenCite(cid)}
                  title={`${doc.docName}${doc.locationTag ? ` — ${doc.locationTag}` : ""}`}
                >
                  <NotebookCiteIcon size={14} />
                  <span className="ctx-row-label">{doc.shortLabel || doc.locationTag}</span>
                </button>
              ))}
            </div>
          </section>
        )}
      </div>

      <div className="side-footer">
        {loggedIn ? (
          <div className="account-row">
            <div className="avatar">{user.initials}</div>
            <div className="account-info">
              <div className="account-name">{user.name}</div>
              <div className="account-email">{user.email}</div>
            </div>
            <button type="button" className="btn-auth" onClick={onLogout}>
              Đăng xuất
            </button>
          </div>
        ) : (
          <button type="button" className="btn-auth login-cta" onClick={onOpenLogin}>
            Đăng nhập
          </button>
        )}
      </div>
    </aside>
  );
}
