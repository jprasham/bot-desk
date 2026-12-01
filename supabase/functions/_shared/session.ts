// Which trading session a newly saved rule version starts in.
// Before today's open (on a trading day) -> today; otherwise the next trading day.
const IST_OFFSET_MIN = 330;

export function istNow(now = new Date()): { date: string; minutes: number; weekday: number } {
  const t = new Date(now.getTime() + IST_OFFSET_MIN * 60_000);
  return { date: t.toISOString().slice(0, 10), minutes: t.getUTCHours() * 60 + t.getUTCMinutes(), weekday: t.getUTCDay() };
}

const addDays = (iso: string, n: number) => {
  const t = new Date(`${iso}T00:00:00Z`); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10);
};
const isWeekday = (iso: string) => { const w = new Date(`${iso}T00:00:00Z`).getUTCDay(); return w !== 0 && w !== 6; };

export function effectiveSession(holidays: Set<string>, marketOpen: string, now = new Date()): string {
  const { date, minutes } = istNow(now);
  const [h, m] = marketOpen.split(":").map(Number);
  const tradingDay = (iso: string) => isWeekday(iso) && !holidays.has(iso);
  if (tradingDay(date) && minutes < h * 60 + m) return date;
  let d = addDays(date, 1);
  while (!tradingDay(d)) d = addDays(d, 1);
  return d;
}
