import React, { useState } from "react";
import { AdminApp } from "./components/AdminApp";
import { LawChatApp } from "./components/LawChatApp";

function isAdminPath() {
  return typeof window !== "undefined" && window.location.pathname.startsWith("/admin");
}

export default function App() {
  const [view, setView] = useState(isAdminPath() ? "admin" : "chat");

  const switchView = (next) => {
    setView(next);
    if (typeof window !== "undefined") {
      window.history.pushState({}, "", next === "admin" ? "/admin" : "/");
    }
  };

  if (view === "admin") {
    return <AdminApp onOpenChat={() => switchView("chat")} />;
  }
  return <LawChatApp onOpenAdmin={() => switchView("admin")} />;
}
