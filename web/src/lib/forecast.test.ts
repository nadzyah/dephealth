import { describe, expect, it } from "vitest";

import { MINIMUM_HISTORY_DAYS, forecastPeriod, insufficientHistory } from "./forecast";

describe("forecastPeriod", () => {
    it("reads a one month horizon as the coming month", () => {
        expect(forecastPeriod(1)).toBe("over the coming month");
    });

    it("names the month a longer horizon ends on", () => {
        expect(forecastPeriod(3)).toBe("in the month ending 3 months ahead");
    });

    it("falls back to the horizon when none is given", () => {
        expect(forecastPeriod(null)).toBe("over the forecast horizon");
        expect(forecastPeriod(undefined)).toBe("over the forecast horizon");
    });
});

describe("insufficientHistory", () => {
    it("states the threshold the schema applies", () => {
        expect(MINIMUM_HISTORY_DAYS).toBe(60);
        expect(insufficientHistory).toBe("under 60 days of download history");
    });
});
