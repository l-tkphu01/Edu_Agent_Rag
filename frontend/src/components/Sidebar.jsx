import React from "react";
import { LAW_DOCS } from "../data/lawDocs";
import { BrandBookIcon, NotebookCiteIcon, PlusIcon } from "./Icons";

export function Sidebar({
  sessions,
  activeSession,
  docMap = LAW_DOCS,
  onSelectSession,
  onNewChat,
  onOpenCite,
  onOpenAdmin,
  loggedIn,
  user,
  onOpenLogin,
  onLogout,
}) {
  const todayList = sessions.filter((s) => s.group === "today");
  const pastList = sessions.filter((s) => s.group === "past");
  const contextDocs = activeSession?.contextDocs || [];

  return (
    <aside className="sidebar" aria-label="Thanh bên ngữ cảnh và phiên chat">
      <div className="brand">
        <div className="brand-mark">
          <BrandBookIcon />
        </div>
        <div>
          <div className="brand-name">LuậtGD</div>
          <div className="brand-sub">Trợ lý Luật Giáo dục VN</div>
        </div>
      </div>

      <div className="side-action">
        <button type="button" className="btn-new-chat" onClick={onNewChat}>
          <PlusIcon size={15} />
          <span>Cuộc trò chuyện mới</span>
        </button>
      </div>

      <div className="side-scroll">
        <section aria-label="Ngữ cảnh phiên chat hiện tại">
          <h2 className="side-lbl">Ngữ cảnh phiên hiện tại</h2>
          <div className="context-card">
            <div className="ctx-topic">
              {activeSession ? activeSession.title : "Chưa bắt đầu cuộc trò chuyện"}
            </div>

            {contextDocs.length ? (
              <div className="ctx-chips">
                {contextDocs.map((cid) => {
                  const doc = docMap[cid];
                  if (!doc) return null;
                  return (
                    <button
                      type="button"
                      key={cid}
                      className="ctx-chip"
                      onClick={() => onOpenCite(cid)}
                    >
                      <span className="ctx-chip-left">
                        <NotebookCiteIcon size={14} />
                        <span>{doc.docName}</span>
                      </span>
                      <small>{doc.shortLabel}</small>
                    </button>
                  );
                })}
              </div>
            ) : (
              <div className="ctx-empty">
                Đặt câu hỏi để tách yêu cầu tra cứu trước khi đối chiếu văn bản luật.
              </div>
            )}
          </div>
        </section>

        <section aria-label="Lịch sử phiên chat">
          {todayList.length > 0 && (
            <>
              <h2 className="side-lbl">Hôm nay</h2>
              <div className="history-group">
                {todayList.map((s) => (
                  <button
                    type="button"
                    key={s.id}
                    className={`hist-item ${s.id === activeSession?.id ? "active" : ""}`}
                    onClick={() => onSelectSession(s.id)}
                  >
                    <span className="hist-title">{s.title}</span>
                    <span className="hist-date">{s.date}</span>
                  </button>
                ))}
              </div>
            </>
          )}

          {pastList.length > 0 && (
            <>
              <h2 className="side-lbl" style={{ marginTop: 14 }}>
                7 ngày qua
              </h2>
              <div className="history-group">
                {pastList.map((s) => (
                  <button
                    type="button"
                    key={s.id}
                    className={`hist-item ${s.id === activeSession?.id ? "active" : ""}`}
                    onClick={() => onSelectSession(s.id)}
                  >
                    <span className="hist-title">{s.title}</span>
                    <span className="hist-date">{s.date}</span>
                  </button>
                ))}
              </div>
            </>
          )}
        </section>
      </div>

      <div className="side-footer">
        {onOpenAdmin && (
          <button
            type="button"
            className="btn-auth"
            style={{ width: "100%", marginBottom: 10 }}
            onClick={onOpenAdmin}
          >
            Quản trị Chunking
          </button>
        )}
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
