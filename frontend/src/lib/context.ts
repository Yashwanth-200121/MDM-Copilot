import { createContext, useContext } from "react";
import type { User } from "./api";

export type AppCtx = {
  user: User;
  openSource: (chunkId: string) => void;
  send: (text: string) => void;
};
export const AppContext = createContext<AppCtx | null>(null);
export function useApp(): AppCtx {
  const c = useContext(AppContext);
  if (!c) throw new Error("AppContext missing");
  return c;
}
