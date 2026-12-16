import React from "react";

/**
 * Icon sổ tay trích dẫn (Notebook SVG) vẽ riêng cho thẻ trích dẫn điều luật.
 * Tự đổi phối màu khi nằm trên nền xanh đậm (active).
 */
export function NotebookCiteIcon({ size = 15, active = false, className = "" }) {
  const cover = active ? "#ffffff" : "#1d4ed8";
  const page = active ? "#dbeafe" : "#f8fbff";
  const spine = active ? "#93c5fd" : "#1e3a8a";
  const line = active ? "#1d4ed8" : "#60a5fa";
  const ribbon = active ? "#fde047" : "#0284c7";
  const ring = active ? "#1d4ed8" : "#ffffff";

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      aria-hidden="true"
    >
      {/* Bìa sổ phía sau */}
      <rect x="4" y="2.5" width="16" height="19" rx="3" fill={cover} />
      {/* Gáy sổ bên trái */}
      <path
        d="M4 5.5C4 3.84 5.34 2.5 7 2.5H8.5V21.5H7C5.34 21.5 4 20.16 4 18.5V5.5Z"
        fill={spine}
      />
      {/* Trang giấy sáng bên trong */}
      <rect x="8.5" y="4" width="10" height="16" rx="1.6" fill={page} />
      {/* Dải đánh dấu trang (bookmark ribbon) */}
      <path d="M15.1 4H17.6V10.6L16.35 9.4L15.1 10.6V4Z" fill={ribbon} />
      {/* Đường kẻ nội dung sổ tay */}
      <path
        d="M10.4 8.2H13.6M10.4 11.4H16.5M10.4 14.3H16.5M10.4 17.2H14.4"
        stroke={line}
        strokeWidth="1.35"
        strokeLinecap="round"
      />
      {/* Vòng gáy lò xo tinh giản */}
      <circle cx="6.25" cy="7.2" r="1.05" fill={ring} />
      <circle cx="6.25" cy="12" r="1.05" fill={ring} />
      <circle cx="6.25" cy="16.8" r="1.05" fill={ring} />
    </svg>
  );
}

export function BrandBookIcon({ size = 21 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M4 5.5C4 4.67 4.67 4 5.5 4H11c1.1 0 2 .9 2 2v13.5c-.7-.5-1.5-.8-2.4-.8H5.5A1.5 1.5 0 0 1 4 17.2V5.5Z"
        stroke="#ffffff"
        strokeWidth="1.8"
      />
      <path
        d="M20 5.5C20 4.67 19.33 4 18.5 4H13c-1.1 0-2 .9-2 2v13.5c.7-.5 1.5-.8 2.4-.8h5.1a1.5 1.5 0 0 0 1.5-1.5V5.5Z"
        stroke="#bfdbfe"
        strokeWidth="1.8"
      />
      <path
        d="M7.4 9h2.2M14.4 9h2.2M7.4 12.2h2.2M14.4 12.2h2.2"
        stroke="#ffffff"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
    </svg>
  );
}

export function DocIcon({ size = 15 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z" />
      <path d="M14 2v6h6M9 13h6M9 17h4" />
    </svg>
  );
}

export function SendIcon({ size = 17 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M22 2 11 13" />
      <path d="M22 2 15 22l-4-9-9-4Z" />
    </svg>
  );
}

export function StopIcon({ size = 13 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <rect x="5" y="5" width="14" height="14" rx="3" />
    </svg>
  );
}

export function PlusIcon({ size = 14 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.3"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M12 5v14M5 12h14" />
    </svg>
  );
}

export function TrashIcon({ size = 14 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6" />
    </svg>
  );
}

export function CloseIcon({ size = 15 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M18 6 6 18M6 6l12 12" />
    </svg>
  );
}

export function ExpandIcon({ size = 14 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
    </svg>
  );
}

export function MenuIcon({ size = 17 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      aria-hidden="true"
    >
      <path d="M4 7h16M4 12h16M4 17h16" />
    </svg>
  );
}

export function ClockIcon({ size = 14 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}

export function ChevronLeftIcon({ size = 15 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.3"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M15 6l-6 6 6 6" />
    </svg>
  );
}

export function ChevronRightIcon({ size = 15 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.3"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M9 6l6 6-6 6" />
    </svg>
  );
}
