/**
 * How a forecast is described in words. Here rather than in the screens that
 * render it, so the report table, the package page and the registry page say
 * the same thing and the wording can be tested without a DOM.
 */

/**
 * The history a forecast needs, in days. The same threshold as the
 * forecast_history_rule constraint of migration 0011 and MINIMUM_HISTORY_DAYS
 * in the model package: the registry publishes a trailing window of about
 * ninety days, so a longer requirement could never be met.
 */
export const MINIMUM_HISTORY_DAYS = 60;

export const insufficientHistory = `under ${MINIMUM_HISTORY_DAYS} days of download history`;

/**
 * The period a forecast covers. The forecast is downloads in the thirty days
 * ending at the horizon, so one month reads as the coming month and a longer
 * horizon names the month it ends on.
 */
export function forecastPeriod(horizonMonths: number | null | undefined): string {
    if (horizonMonths === 1) return "over the coming month";
    if (horizonMonths && horizonMonths > 1)
        return `in the month ending ${horizonMonths} months ahead`;
    return "over the forecast horizon";
}
