import React from "react";
import { AdminApp } from "./components/AdminApp";
import { LawChatApp } from "./components/LawChatApp";

function isAdminPath() {
  return typeof window !== "undefined" && window.location.pathname.startsWith("/admin");
}

class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, errorMessage: "" };
  }

  static getDerivedStateFromError(error) {
    return {
      hasError: true,
      errorMessage: error?.message || "Đã xảy ra lỗi hiển thị không mong muốn.",
    };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          style={{
            minHeight: "100vh",
            display: "grid",
            placeItems: "center",
            padding: 24,
            background: "var(--bg-app, #fcfcfa)",
            color: "var(--ink, #111820)",
          }}
        >
          <div
            style={{
              maxWidth: 420,
              width: "100%",
              background: "#ffffff",
              border: "1px solid #e2e2da",
              borderRadius: 14,
              padding: "20px 22px",
              display: "flex",
              flexDirection: "column",
              gap: 10,
              textAlign: "center",
            }}
          >
            <strong style={{ fontSize: 16, color: "#072c36" }}>
              Giao diện vừa gặp sự cố tạm thời
            </strong>
            <span style={{ fontSize: 13, color: "#5f6f7d", lineHeight: 1.5 }}>
              {this.state.errorMessage}
            </span>
            <div>
              <button
                type="button"
                className="btn-sm ok"
                onClick={() => this.setState({ hasError: false, errorMessage: "" })}
              >
                Khôi phục giao diện
              </button>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function App() {
  // Site Admin hoàn toàn tách biệt: chỉ mở khi người quản trị tự truy cập đúng URL /admin
  if (isAdminPath()) {
    return (
      <AppErrorBoundary>
        <AdminApp
          onOpenChat={() => {
            if (typeof window !== "undefined") {
              window.location.assign("/");
            }
          }}
        />
      </AppErrorBoundary>
    );
  }
  return (
    <AppErrorBoundary>
      <LawChatApp />
    </AppErrorBoundary>
  );
}
