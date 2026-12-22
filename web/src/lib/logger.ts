/**
 * One place that writes to the console, so a message can be found, silenced or
 * pointed at a collector without hunting through components.
 *
 * Nothing here records a report token or a manifest. A token is a capability:
 * whoever holds it can read the assessment, and a log is a place things leak
 * from. That promise is kept here rather than at the call sites, which pass
 * whole request paths and would each have to remember.
 */

type Level = "debug" | "info" | "warn" | "error";

const order: Record<Level, number> = { debug: 10, info: 20, warn: 30, error: 40 };

const REDACTED = "[redacted]";

// A token reaches the console inside a path, since that is where it travels:
// /api/v1/reports/<token> on the wire and /r/<token> in the address bar. What
// follows the token is kept, because a package name is not a secret and is
// what makes a line worth reading
const TOKEN_IN_PATH = /\/(reports|r)\/[^/?#]+/g;

function withoutTokens(value: unknown): unknown {
    return typeof value === "string" ? value.replace(TOKEN_IN_PATH, `/$1/${REDACTED}`) : value;
}

function scrub(context?: Record<string, unknown>): Record<string, unknown> | undefined {
    if (!context) return context;

    return Object.fromEntries(
        Object.entries(context).map(([key, value]) => [
            key,
            key === "token" ? REDACTED : withoutTokens(value),
        ]),
    );
}

const threshold: number =
    order[(import.meta.env.VITE_LOG_LEVEL as Level) ?? (import.meta.env.DEV ? "debug" : "info")] ??
    order.info;

function write(level: Level, message: string, context?: Record<string, unknown>) {
    if (order[level] < threshold) return;

    const safe = withoutTokens(message) as string;
    const entry = {
        at: new Date().toISOString(),
        level,
        message: safe,
        ...scrub(context),
    };

    const line = level === "debug" ? "log" : level;
    console[line as "log" | "info" | "warn" | "error"](`[dephealth] ${safe}`, entry);
}

export const logger = {
    debug: (message: string, context?: Record<string, unknown>) => write("debug", message, context),
    info: (message: string, context?: Record<string, unknown>) => write("info", message, context),
    warn: (message: string, context?: Record<string, unknown>) => write("warn", message, context),
    error: (message: string, context?: Record<string, unknown>) => write("error", message, context),
};
