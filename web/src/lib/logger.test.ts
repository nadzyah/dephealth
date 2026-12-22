import { afterEach, describe, expect, it, vi } from "vitest";

import { logger } from "./logger";

const TOKEN = "2f8c41b9d7e04a6fb3c5091e7a62d8f4";

/** Everything the logger wrote, as one string, so a leak cannot hide in a field. */
function written(calls: unknown[][]): string {
    return calls.map((call) => JSON.stringify(call)).join("\n");
}

afterEach(() => {
    vi.restoreAllMocks();
});

describe("logger", () => {
    it("keeps a report token out of a logged request path", () => {
        const spy = vi.spyOn(console, "error").mockImplementation(() => {});

        logger.error("request failed before a response", {
            path: `/api/v1/reports/${TOKEN}`,
            problem: "network",
        });

        expect(written(spy.mock.calls)).not.toContain(TOKEN);
        expect(written(spy.mock.calls)).toContain("/reports/[redacted]");
    });

    it("keeps what follows the token, which is not a secret", () => {
        const spy = vi.spyOn(console, "warn").mockImplementation(() => {});

        logger.warn("request refused", {
            path: `/api/v1/reports/${TOKEN}/entries/serde`,
            status: 404,
        });

        expect(written(spy.mock.calls)).not.toContain(TOKEN);
        expect(written(spy.mock.calls)).toContain("/reports/[redacted]/entries/serde");
    });

    it("redacts the token in an address the browser shows", () => {
        const spy = vi.spyOn(console, "error").mockImplementation(() => {});

        logger.error("a component failed to render", { at: `/r/${TOKEN}/p/tokio` });

        expect(written(spy.mock.calls)).not.toContain(TOKEN);
        expect(written(spy.mock.calls)).toContain("/r/[redacted]/p/tokio");
    });

    it("redacts a token passed on its own", () => {
        const spy = vi.spyOn(console, "info").mockImplementation(() => {});

        logger.info("opened a report", { token: TOKEN });

        expect(written(spy.mock.calls)).not.toContain(TOKEN);
    });

    it("redacts a token that reaches the message rather than the context", () => {
        const spy = vi.spyOn(console, "error").mockImplementation(() => {});

        logger.error(`no answer for /api/v1/reports/${TOKEN}`);

        expect(written(spy.mock.calls)).not.toContain(TOKEN);
    });

    it("leaves everything else alone", () => {
        const spy = vi.spyOn(console, "warn").mockImplementation(() => {});

        logger.warn("request refused", { path: "/api/v1/packages/serde", status: 503, ms: 12 });

        expect(written(spy.mock.calls)).toContain("/api/v1/packages/serde");
        expect(written(spy.mock.calls)).toContain("503");
    });
});
