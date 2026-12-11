"use client";

import { useEffect, useState } from "react";
import { ErrorPanel, StatusNotice } from "@papita/ui";

import { createAppClient, type ServiceInfo } from "@/lib/api";

export function ServiceInfoPanel() {
  const [info, setInfo] = useState<ServiceInfo | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    let active = true;
    createAppClient()
      .serviceInfo()
      .then((value) => {
        if (active) setInfo(value);
      })
      .catch((reason: unknown) => {
        if (active) setError(reason);
      });
    return () => {
      active = false;
    };
  }, []);

  if (error) return <ErrorPanel error={error} autoFocus={false} />;
  if (!info) return <StatusNotice>Loading the service information…</StatusNotice>;
  return (
    <p>
      API {info.name} {info.version}
    </p>
  );
}
