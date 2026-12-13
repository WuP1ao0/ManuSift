import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex w-fit shrink-0 items-center justify-center gap-1 overflow-hidden rounded-full border px-2 py-0.5 text-[11px] font-semibold tracking-[0.02em] whitespace-nowrap transition-[color,box-shadow] focus-visible:border-ring focus-visible:ring-[2px] focus-visible:ring-ring/50 [&>svg]:pointer-events-none [&>svg]:size-3",
  {
    variants: {
      variant: {
        default: "border-transparent bg-primary text-primary-foreground",
        secondary: "border-border bg-muted text-foreground-secondary",
        outline: "border-border bg-background text-foreground",
        sevHigh: "border-sev-high-border bg-sev-high-bg text-sev-high uppercase",
        sevMedium:
          "border-sev-medium-border bg-sev-medium-bg text-sev-medium uppercase",
        sevLow: "border-sev-low-border bg-sev-low-bg text-sev-low uppercase",
        sevInfo: "border-sev-info-border bg-sev-info-bg text-sev-info uppercase",
        verdictClean:
          "border-verdict-clean-border bg-verdict-clean-bg text-verdict-clean uppercase",
        verdictSuspect:
          "border-verdict-suspect-border bg-verdict-suspect-bg text-verdict-suspect uppercase",
        verdictFlagged:
          "border-verdict-flagged-border bg-verdict-flagged-bg text-verdict-flagged uppercase",
        duration:
          "border-border bg-muted font-mono text-muted-foreground tabular-nums",
      },
    },
    defaultVariants: {
      variant: "secondary",
    },
  },
);

function Badge({
  className,
  variant = "secondary",
  asChild = false,
  ...props
}: React.ComponentProps<"span"> &
  VariantProps<typeof badgeVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : "span";

  return (
    <Comp
      data-slot="badge"
      data-variant={variant}
      className={cn(badgeVariants({ variant }), className)}
      {...props}
    />
  );
}

export { Badge, badgeVariants };
