import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatMoney, formatNumber } from "@/lib/utils";

/** Position-level parts of a suggestion (computed server-side from the model's weights). */
export type Position = {
  ticker: string;
  name: string;
  asset_class: string;
  category?: string | null;
  current_weight: number;
  target_weight: number;
  action: "buy" | "add" | "hold" | "trim" | "sell";
  reason: string;
};
export type Trade = { ticker: string; name: string; side: "buy" | "sell"; units: number; price: number; amount: number; tax_note?: string };
export type Rebalance = {
  currency: string;
  portfolio_value: number;
  trades: Trade[];
  total_sells: number;
  total_buys: number;
  cash_left: number;
  unpriced: string[];
};
export type ContributionPlan = { cadence: string; amount: number; split: { ticker: string; name: string; amount: number }[] };

const ACTION_STYLE: Record<Position["action"], string> = {
  buy: "bg-success/15 text-success",
  add: "bg-success/15 text-success",
  hold: "bg-muted text-muted-foreground",
  trim: "bg-destructive/10 text-destructive",
  sell: "bg-destructive/10 text-destructive",
};

function ActionBadge({ action }: { action: Position["action"] }) {
  return <span className={`rounded-full px-2 py-0.5 text-xs font-medium capitalize ${ACTION_STYLE[action]}`}>{action}</span>;
}

export function PositionsTable({ positions }: { positions: Position[] }) {
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Instrument</TableHead>
            <TableHead>Action</TableHead>
            <TableHead className="text-right">Now</TableHead>
            <TableHead className="text-right">Target</TableHead>
            <TableHead className="min-w-64">Why this one</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {positions.map((p) => (
            <TableRow key={p.ticker}>
              <TableCell>
                <p className="font-medium">{p.ticker}</p>
                <p className="text-xs text-muted-foreground">
                  {p.name}
                  {p.category ? ` · ${p.category}` : ""}
                </p>
              </TableCell>
              <TableCell>
                <ActionBadge action={p.action} />
              </TableCell>
              <TableCell className="text-right tabular-nums text-muted-foreground">{p.current_weight.toFixed(1)}%</TableCell>
              <TableCell className="text-right font-medium tabular-nums">{p.target_weight.toFixed(1)}%</TableCell>
              <TableCell className="text-sm leading-snug">{p.reason}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

export function TradesTable({ rebalance }: { rebalance: Rebalance }) {
  const { currency, trades } = rebalance;
  if (trades.length === 0) {
    return <p className="text-muted-foreground">Your portfolio is already within 1 percentage point of these weights; no trades needed.</p>;
  }
  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Trade</TableHead>
              <TableHead className="text-right">Units</TableHead>
              <TableHead className="text-right">Price</TableHead>
              <TableHead className="text-right">Amount</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {trades.map((t) => (
              <TableRow key={t.ticker}>
                <TableCell>
                  <span className={`font-medium capitalize ${t.side === "sell" ? "text-destructive" : "text-success"}`}>{t.side}</span>{" "}
                  <span className="font-medium">{t.ticker}</span>
                  <p className="text-xs text-muted-foreground">
                    {t.name}
                    {t.tax_note ? ` · ${t.tax_note}` : ""}
                  </p>
                </TableCell>
                <TableCell className="text-right tabular-nums">{formatNumber(t.units, Number.isInteger(t.units) ? 0 : 2)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatMoney(t.price, currency)}</TableCell>
                <TableCell className="text-right font-medium tabular-nums">{formatMoney(t.amount, currency)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <div className="flex flex-wrap gap-2 text-xs">
        <Badge variant="secondary">Sells {formatMoney(rebalance.total_sells, currency)}</Badge>
        <Badge variant="secondary">Buys {formatMoney(rebalance.total_buys, currency)}</Badge>
        <Badge variant="outline">Left in cash {formatMoney(rebalance.cash_left, currency)}</Badge>
      </div>
      <p className="text-xs text-muted-foreground">
        Whole units at the latest available prices, before brokerage, taxes and price moves. Selling can trigger capital gains tax; see
        the Tax notes page.
        {rebalance.unpriced.length > 0 && ` No live price for ${rebalance.unpriced.join(", ")}, so no trade is shown for it.`}
      </p>
    </div>
  );
}

export function ContributionSplit({ plan, currency }: { plan: ContributionPlan; currency: string }) {
  return (
    <div className="space-y-2">
      <p className="text-muted-foreground">
        Your {plan.cadence} contribution of {formatMoney(plan.amount, currency)}, split by target weight:
      </p>
      <div className="flex flex-wrap gap-2">
        {plan.split.map((s) => (
          <Badge key={s.ticker} variant="secondary" title={s.name}>
            {s.ticker}: {formatMoney(s.amount, currency)}
          </Badge>
        ))}
      </div>
    </div>
  );
}

/** One line per position: for side-by-side comparisons such as the scenario cards. */
export function PositionsCompact({ positions }: { positions: Position[] }) {
  return (
    <ul className="divide-y rounded-md border">
      {positions.map((p) => (
        <li key={p.ticker} className="flex items-center justify-between gap-2 px-2.5 py-1.5" title={p.reason}>
          <span className="min-w-0">
            <span className="font-medium">{p.ticker}</span>
            <span className="block truncate text-xs text-muted-foreground">{p.name}</span>
          </span>
          <span className="flex shrink-0 items-center gap-2">
            <ActionBadge action={p.action} />
            <span className="w-12 text-right font-medium tabular-nums">{p.target_weight.toFixed(0)}%</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
