import React from "react";
import { AdminApp } from "./components/AdminApp";
import { LawChatApp } from "./components/LawChatApp";

function isAdminPath() {
  return typeof window !== "undefined" && window.location.pathname.startsWith("/admin");
}

export default function App() {
  // Site Admin hoàn toàn tách biệt: chỉ mở khi người quản trị tự truy cập đúng URL /admin
  if (isAdminPath()) {
    return (
      <AdminApp
        onOpenChat={() => {
          if (typeof window !== "undefined") {
            window.location.assign("/");
          }
        }}
      />
    );
  }
  return <LawChatApp />;
}
