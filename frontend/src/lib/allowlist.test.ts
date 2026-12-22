import { checkStartUrl, hostMatches } from "./allowlist";

// Mirrors backend tests in tests/backend/unit/test_policy.py: the server stays authoritative.
describe("allow-list preview", () => {
  it("pattern without port matches default ports only", () => {
    expect(hostMatches("example.com", "example.com")).toBe(true);
    expect(hostMatches("example.com:8080", "example.com")).toBe(false);
    expect(hostMatches("localhost:8080", "localhost:8080")).toBe(true);
    expect(hostMatches("localhost:9000", "localhost:8080")).toBe(false);
  });

  it("wildcards match subdomains only, never private literals", () => {
    expect(hostMatches("shop.example.com", "*.example.com")).toBe(true);
    expect(hostMatches("example.com", "*.example.com")).toBe(false);
    expect(checkStartUrl("http://127.0.0.1", ["*.0.0.1"]).ok).toBe(false);
  });

  it("rejects non-http schemes and off-list hosts with a message", () => {
    expect(checkStartUrl("file:///etc/passwd", ["localhost:8080"])).toEqual({
      ok: false,
      message: "Only http and https addresses can be opened.",
    });
    const r = checkStartUrl("http://evil.test", ["localhost:8080"]);
    expect(r.ok).toBe(false);
    expect(checkStartUrl("http://localhost:8080/login", ["localhost:8080"]).ok).toBe(true);
    expect(checkStartUrl("", ["localhost:8080"]).ok).toBe(true);
  });
});
