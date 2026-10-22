/** Rafraîchit les vues d'une œuvre à chaque événement SSE (`/works/:id/events`). */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { workQueryKey } from "./api";

export function useWorkEvents(workId: string) {
  const queryClient = useQueryClient();
  useEffect(() => {
    const source = new EventSource(`/api/works/${workId}/events`);
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
      void queryClient.invalidateQueries({ queryKey: ["works"] });
      void queryClient.invalidateQueries({ queryKey: ["budget"] });
    };
    source.onmessage = refresh;
    return () => source.close();
  }, [workId, queryClient]);
}
