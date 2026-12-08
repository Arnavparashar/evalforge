// Liveness probe for the web container. Deliberately independent of the API's health.
export function GET(): Response {
  return Response.json({ status: "ok" });
}
