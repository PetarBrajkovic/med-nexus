import { createContext, useContext } from "solid-js";
import { requestApi } from "./api";

export const SessionApi = createContext(requestApi);

export function useSessionApi() {
  return useContext(SessionApi);
}
