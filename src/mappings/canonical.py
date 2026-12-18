"""Canonical financial line items for cross-company comparability.

Different filers report the same economic concept under different US-GAAP XBRL
tags (e.g. Apple's revenue is ``RevenueFromContractWithCustomerExcludingAssessedTax``
while another company uses ``Revenues`` or ``SalesRevenueNet``). To compare across
companies we resolve each concept to a single **canonical field** with a stable
snake_case key, by trying an ordered list of candidate tags and taking the first
one available for a given period.

This registry is the single source of truth for "what standardized fields exist
and how to find them in raw XBRL". The candidate tag lists are seeded from
``xbrl_tags.py`` (PRIORITY_TAGS / ALTERNATIVE_TAGS / XBRL_TAG_MAPPING).
"""

from dataclasses import dataclass, field
from typing import Dict, Tuple

from .sectors import BANK, INSURANCE, REIT

# Statement groupings
INCOME = "income"
BALANCE = "balance"
CASHFLOW = "cashflow"
PER_SHARE = "per_share"
SHARES = "shares"

# Units, mapped to the keys used inside an XBRL fact's "units" dict.
UNIT_USD = "USD"
UNIT_USD_PER_SHARE = "USD_per_share"
UNIT_SHARES = "shares"

UNIT_TO_XBRL: Dict[str, str] = {
    UNIT_USD: "USD",
    UNIT_USD_PER_SHARE: "USD/shares",
    UNIT_SHARES: "shares",
}

# Period kind: instant facts (balance-sheet snapshots, share counts) have only an
# "end"; duration facts (flows over a period) have "start"+"end".
DURATION = "duration"
INSTANT = "instant"

# Sign normalization. "as_reported" keeps the filed value; "abs" stores the
# magnitude so outflow concepts (capex, dividends, buybacks, repayments) are
# comparable regardless of whether a filer signs them negative. "net" is an
# outflow net of an inflow (acquisitions, net of the cash acquired), stored as
# paid: positive pays, negative brings cash in. A filing that signs its gross
# outflows negative has it turned back (BUG-127).
SIGN_AS_REPORTED = "as_reported"
SIGN_ABS = "abs"
SIGN_NET = "net"


@dataclass(frozen=True)
class CanonicalField:
    """One standardized line item and how to resolve it from raw XBRL."""

    key: str
    label: str
    statement: str
    unit: str
    kind: str
    tags: Tuple[str, ...]
    sign: str = SIGN_AS_REPORTED
    description: str = ""
    # Sectors for which this field is a *core* expectation (drives quality scoring
    # and coverage grouping). Empty = general/operating-company field. The field is
    # always attempted for every company; this only affects what's "required".
    sectors: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def xbrl_unit(self) -> str:
        """The key to look up inside a fact's ``units`` dict (e.g. 'USD')."""
        return UNIT_TO_XBRL[self.unit]


# Ordered registry. Order is cosmetic for output; per-field `tags` order is what
# drives resolution priority (first available tag wins for a period).
CANONICAL_FIELDS: Tuple[CanonicalField, ...] = (
    # ---------------- Income statement (duration) ----------------
    CanonicalField(
        "revenue", "Revenue", INCOME, UNIT_USD, DURATION,
        (
            "Revenues",
            # A total too: banks, broker-dealers and card issuers present revenue net of interest expense,
            # of which their contract revenue is a part (AXP's $41.30B of $72.23B for FY2025, BUG-099).
            "RevenuesNetOfInterestExpense",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueNet",
            "SalesRevenueGoodsNet",
        ),
        description="Total net revenue / sales. For banks, derived from net interest "
                    "income + noninterest income when no single tag is filed, or the "
                    "figure filed is under 0.8 of the two (a part of it: "
                    "xbrl_parser._bank_revenue_parts). A figure "
                    "the year's other figures show isn't its revenue gives way "
                    "(XBRLParser._revenue_set_aside), and one its own filing's "
                    "income statement shows is a part isn't read "
                    "(xbrl_parser._revenue_parts_shown).",
    ),
    CanonicalField(
        "cost_of_revenue", "Cost of Revenue", INCOME, UNIT_USD, DURATION,
        ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices"),
        description="Cost of revenue, with the direct cost lines (managed care's medical costs, a lessor's "
                    "direct costs of its leased property) its filing's total costs show beside it "
                    "(xbrl_parser._cost_lines_in_cost_of_revenue); a cost of goods and a cost of services "
                    "its filing's income statement shows as its cost of revenue, with no whole tagged, "
                    "summed (xbrl_parser._cost_parts_summed).",
    ),
    CanonicalField(
        "gross_profit", "Gross Profit", INCOME, UNIT_USD, DURATION,
        ("GrossProfit",),
    ),
    CanonicalField(
        "operating_expenses", "Operating Expenses", INCOME, UNIT_USD, DURATION,
        ("OperatingExpenses",),
    ),
    CanonicalField(
        "rd_expense", "R&D Expense", INCOME, UNIT_USD, DURATION,
        ("ResearchAndDevelopmentExpense",),
    ),
    CanonicalField(
        "sga_expense", "SG&A Expense", INCOME, UNIT_USD, DURATION,
        ("SellingGeneralAndAdministrativeExpense",),
    ),
    CanonicalField(
        "operating_income", "Operating Income", INCOME, UNIT_USD, DURATION,
        ("OperatingIncomeLoss",),
    ),
    CanonicalField(
        "interest_expense", "Interest Expense", INCOME, UNIT_USD, DURATION,
        (
            "InterestExpense",
            # The 2024 taxonomy's split of InterestExpense, the income statement's line, which filers moved to for
            # FY2024 on (JNJ, LLY, MRK, KLAC: the nonoperating one; COHR, IBKR and the banks: the operating one),
            # each the InterestExpense figure its filer tagged in the years both are tagged (in 380 of 393 annual
            # periods the nonoperating one, 67 of 73 the operating one).
            # Before the parts and the other bases below, as InterestExpense is: a 10-K tags its line beside a note's
            # interest on debt (SHW), interest incurred with the capitalized part (APD: $616M beside $214M expensed)
            # or a part (MCHP's InterestExpenseOther, $5.5M beside $259M), while its 10-Qs tag the line alone, and a
            # quarter that is the year less nine months took the two bases (APD's Q4 FY2025, $470M). Nonoperating
            # before operating (ETN tags both, the same figure). Not the net tags (InterestIncomeExpenseNonoperatingNet
            # and InterestIncomeExpenseNet are net of interest income: NKE, EMR, NEM file only those) (BUG-431).
            "InterestExpenseNonoperating",
            "InterestExpenseOperating",
            "InterestExpenseDebt",
            "InterestAndDebtExpense",
            "InterestExpenseBorrowings",
            "InterestExpenseOther",
            "InterestCostsIncurred",
        ),
        description="Interest expense, as the income statement gives it: the first of its tags a period has.",
    ),
    CanonicalField(
        "pretax_income", "Pre-Tax Income", INCOME, UNIT_USD, DURATION,
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ),
    ),
    CanonicalField(
        "income_tax_expense", "Income Tax Expense", INCOME, UNIT_USD, DURATION,
        ("IncomeTaxExpenseBenefit",),
    ),
    CanonicalField(
        "net_income", "Net Income", INCOME, UNIT_USD, DURATION,
        (
            "NetIncomeLoss",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
            "NetIncomeLossAttributableToParent",
            "ProfitLoss",
        ),
    ),
    # Net income less preferred dividends and what participating securities take: the figure basic EPS
    # divides, and what the valuation history's P/E divides the market cap by (Q16). A figure its own
    # filing's EPS x count contradicts isn't read (the parser's ``_to_common_contradicted``). The diluted
    # variant adds back convertibles' costs for diluted EPS, whose count the history doesn't take.
    CanonicalField(
        "net_income_to_common", "Net Income to Common", INCOME, UNIT_USD, DURATION,
        ("NetIncomeLossAvailableToCommonStockholdersBasic",),
    ),

    # ---------------- Per share (duration) ----------------
    # A filer without dilutive securities may tag one figure for both (SCCO FY2011-18,
    # SPG, O): it fills the basic and the diluted field when the separate tag is absent.
    CanonicalField(
        "eps_basic", "EPS Basic", PER_SHARE, UNIT_USD_PER_SHARE, DURATION,
        ("EarningsPerShareBasic", "EarningsPerShareBasicAndDiluted"),
    ),
    CanonicalField(
        "eps_diluted", "EPS Diluted", PER_SHARE, UNIT_USD_PER_SHARE, DURATION,
        ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"),
    ),
    # As the filer tagged it: some tag a quarter's rate or a stray figure in a full-year context (V, CEG, BKNG,
    # PLD's declared 0.01 beside 3.84 paid), kept as filed (BUG-020); DDM's one-payment gate reads around it.
    CanonicalField(
        "dividends_per_share", "Dividends Per Share", PER_SHARE, UNIT_USD_PER_SHARE, DURATION,
        ("CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"),
    ),

    # ---------------- Balance sheet (instant) ----------------
    CanonicalField(
        "total_assets", "Total Assets", BALANCE, UNIT_USD, INSTANT, ("Assets",),
    ),
    CanonicalField(
        "current_assets", "Current Assets", BALANCE, UNIT_USD, INSTANT, ("AssetsCurrent",),
    ),
    CanonicalField(
        "cash_and_equivalents", "Cash and Equivalents", BALANCE, UNIT_USD, INSTANT,
        # A card issuer's or bank's balance-sheet line with its federal funds sold first: AXP's FY2017 $32.927B, its
        # cash and due from banks and interest-bearing deposits, whose CashAndCashEquivalentsAtCarryingValue is a
        # note's part ($4.064B for FY2009), and COF's line beside its total with restricted cash (BUG-261). Read on
        # balance-sheet dates only, as its cash flow statements tag it on their opening balances too.
        ("CashCashEquivalentsAndFederalFundsSold", "CashAndCashEquivalentsAtCarryingValue", "Cash",
         # Then the total with restricted cash: some balance sheets tag nothing else (GE's,
         # CVX's and five more FY2025 10-Ks), and without it net debt was their whole debt
         # (BUG-139). Where a filing tags both, it runs a median 0.4% above the cash line. Read
         # on balance-sheet dates only (xbrl_parser._BALANCE_SHEET_ONLY). Before the cash
         # equivalents, which most filers tag only in a note, as a part of the cash line (PG's
         # FY2025 $8.3B of its $9.556B; BUG-161).
         "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "CashEquivalentsAtCarryingValue"),
        description="Cash and cash equivalents; where a balance sheet tags only the total with restricted "
                    "cash, that total.",
    ),
    CanonicalField(
        "short_term_investments", "Short-Term Investments", BALANCE, UNIT_USD, INSTANT,
        # Then the current securities other filers tag their line as (ORCL's and PFE's available-for-sale debt
        # securities, NVDA's FY2026 debt securities, UNP's held to maturity, KO's other short-term investments),
        # and last the marketable securities in total, which can hold noncurrent ones: read only where no current
        # tag is filed (BUG-221), and not for a bank, whose MarketableSecurities is its whole securities book
        # (``xbrl_parser._UNREAD_BY_SECTOR``; Q20).
        ("ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent",
         "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
         "DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent", "DebtSecuritiesCurrent",
         "HeldToMaturitySecuritiesCurrent", "OtherShortTermInvestments", "MarketableSecurities"),
    ),
    CanonicalField(
        "accounts_receivable", "Accounts Receivable", BALANCE, UNIT_USD, INSTANT,
        ("AccountsReceivableNetCurrent", "AccountsReceivableNet", "ReceivablesNetCurrent"),
    ),
    CanonicalField(
        "inventory", "Inventory", BALANCE, UNIT_USD, INSTANT,
        ("InventoryNet", "EnergyRelatedInventory", "InventoryCrudeOilProductsAndMerchandise"),
    ),
    CanonicalField(
        "ppe_net", "Property, Plant & Equipment (Net)", BALANCE, UNIT_USD, INSTANT,
        # Then the line with finance-lease right-of-use assets, which UNP, HD and TSLA tag instead (BUG-203).
        ("PropertyPlantAndEquipmentNet",
         "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"),
    ),
    CanonicalField(
        "goodwill", "Goodwill", BALANCE, UNIT_USD, INSTANT, ("Goodwill",),
    ),
    CanonicalField(
        "intangible_assets", "Intangible Assets", BALANCE, UNIT_USD, INSTANT,
        ("IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"),
    ),
    CanonicalField(
        "total_liabilities", "Total Liabilities", BALANCE, UNIT_USD, INSTANT, ("Liabilities",),
    ),
    CanonicalField(
        "current_liabilities", "Current Liabilities", BALANCE, UNIT_USD, INSTANT,
        ("LiabilitiesCurrent",),
    ),
    CanonicalField(
        "accounts_payable", "Accounts Payable", BALANCE, UNIT_USD, INSTANT,
        ("AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent"),
    ),
    CanonicalField(
        "long_term_debt", "Long-Term Debt", BALANCE, UNIT_USD, INSTANT,
        # The noncurrent figure or the total, as most filers tag it; then the noncurrent tags of
        # those who file neither (with finance leases, notes, unsecured or convertible debt: VZ,
        # ORCL, GS, NOW), and last the notes payable in total (O) (BUG-125). A filing's total
        # gives way to its noncurrent figure where its current debt holds the current maturities
        # or the total is below it (``xbrl_parser._debt_totals_set_aside``, BUG-141); also to a
        # noncurrent line under a concept not mapped here that makes up the total with the
        # current maturities, read as the date's LongTermDebtNoncurrent (Corpay's
        # LongTermNotesAndLoans; ``xbrl_parser._debt_lines``, BUG-290). Not
        # DebtInstrumentCarryingAmount: often one instrument's, on days with no balance sheet
        # (SLB's $0.5B note at 2020-12-31). A 10-Q that tags none of these reads its line under
        # another concept where its year-end column shows the annual record's figure (ORCL's
        # LongTermNotesAndLoans; ``xbrl_parser._long_term_debt_lines``, BUG-171), or several lines it tags there
        # making that figure up, summed (INCY's convertible and subordinated notes; BUG-420). A figure on a day
        # the filing's balance sheet doesn't show, or under half of another of its kind under a later tag, is a note's
        # or a part, not read (``xbrl_parser._debt_on_balance_sheet_dates``, ``_debt_parts_set_aside``; BUG-319).
        # Then the debt and lease obligations, a total of LongTermDebt's kind (HST's balance sheet's debt beside
        # its facility's LongTermDebt and its senior notes' NotesPayable, 95% of it or less: BUG-409), less its
        # current part as the totals below (BUG-331). A zero a filing tags beside a noncurrent debt line above zero
        # that isn't its current debt gives way to a figure the field reads on the date (TSLA's FY2013;
        # ``xbrl_parser._debt_zeros_set_aside``, BUG-452).
        # Last the totals with current debt of filers that tag no other (GM's
        # LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities, PGR's
        # DebtLongtermAndShorttermCombinedAmount); on a date beside the current debt they hold, which
        # they would count twice, less the current part the same filing tags there, and unread where it
        # tags none (KVUE's, TRV's; ``xbrl_parser._totals_beside_current_debt_set_aside``; BUG-203,
        # BUG-364, Q23). The total with the maturities outranks debt and lease obligations its filing tags beside
        # it where it is the larger as read (MET's, without its securitization entities' debt; BUG-411).
        ("LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations",
         "LongTermNotesPayable", "UnsecuredLongTermDebt", "ConvertibleLongTermNotesPayable",
         "NotesPayable", "DebtAndCapitalLeaseObligations",
         "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
         "DebtLongtermAndShorttermCombinedAmount"),
    ),
    CanonicalField(
        "short_term_debt", "Short-Term Debt", BALANCE, UNIT_USD, INSTANT,
        # A filing's DebtCurrent gives way to its short-term borrowings where it is the debt
        # before a refinancing moved part of it to long-term debt, which then holds that part:
        # the filer tags the part refinanced, and the borrowings are DebtCurrent less it (CVX's;
        # ``xbrl_parser._current_debt_set_aside``, BUG-142). A filing's borrowings and current
        # maturities on separate lines, without a DebtCurrent, are read as one DebtCurrent unless the
        # borrowings already hold them (IBM's); the maturities a filer tags only as
        # LongTermDebtAndCapitalLeaseObligationsCurrent last (UNP's, HD's;
        # ``xbrl_parser._current_debt_combined``, BUG-159). A 10-Q that tags none of these reads its
        # current line under another concept where its year-end column shows the annual record's figure
        # (ORCL's NotesPayableCurrent; ``xbrl_parser._short_term_debt_lines``, BUG-292), unless its long-term
        # debt reads a total the 10-Q shows holding the line (AMGN's 2014-03-31 LongTermDebt; BUG-383).
        # Notes and loans payable, non-bank loans and notes, and the current part of other, convertible or unsecured
        # debt are read as the borrowings or the maturities where a filing tags no such figure (KO's, XYZ's, CRM's,
        # CME's, ADI's; ``xbrl_parser._current_debt_lines``, BUG-415, BUG-453). A figure on a day the filing's
        # balance sheet doesn't show is a note's, not read (GE's $2.0B at
        # 2015-10-09; ``xbrl_parser._debt_on_balance_sheet_dates``, BUG-416).
        ("DebtCurrent", "ShortTermBorrowings", "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
        description="Debt due within a year: short-term borrowings and the current maturities of long-term debt.",
    ),
    CanonicalField(
        "commercial_paper", "Commercial Paper", BALANCE, UNIT_USD, INSTANT,
        # The paper the short-term debt figure doesn't hold, which total debt adds to it: 0.0 where
        # the short-term total the record reads on its date, DebtCurrent or else ShortTermBorrowings,
        # holds it (PG's, LIN's, KO's): the annual reports' for the annual record, the 10-Qs' and
        # 10-Ks' for a quarter, a vintage's own filing's (``xbrl_parser._current_debt_set_aside``,
        # BUG-143, BUG-256, BUG-257). Read on balance-sheet dates only (xbrl_parser._BALANCE_SHEET_ONLY).
        ("CommercialPaper",),
        description="Commercial paper outside the short-term debt figure (a line of its own); 0 where "
                    "the short-term debt holds it.",
    ),
    CanonicalField(
        "total_equity", "Total Stockholders Equity", BALANCE, UNIT_USD, INSTANT,
        ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    ),
    CanonicalField(
        "retained_earnings", "Retained Earnings", BALANCE, UNIT_USD, INSTANT,
        ("RetainedEarningsAccumulatedDeficit",),
    ),
    CanonicalField(
        "additional_paid_in_capital", "Additional Paid-In Capital", BALANCE, UNIT_USD, INSTANT,
        ("AdditionalPaidInCapital", "AdditionalPaidInCapitalCommonStock",
         "CommonStocksIncludingAdditionalPaidInCapital"),
    ),
    CanonicalField(
        "treasury_stock", "Treasury Stock", BALANCE, UNIT_USD, INSTANT, ("TreasuryStockValue",),
    ),

    # ---------------- Cash flow (duration) ----------------
    CanonicalField(
        "operating_cash_flow", "Operating Cash Flow", CASHFLOW, UNIT_USD, DURATION,
        ("NetCashProvidedByUsedInOperatingActivities",
         "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    ),
    CanonicalField(
        "investing_cash_flow", "Investing Cash Flow", CASHFLOW, UNIT_USD, DURATION,
        ("NetCashProvidedByUsedInInvestingActivities",
         "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"),
    ),
    CanonicalField(
        "financing_cash_flow", "Financing Cash Flow", CASHFLOW, UNIT_USD, DURATION,
        ("NetCashProvidedByUsedInFinancingActivities",
         "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"),
    ),
    CanonicalField(
        "capex", "Capital Expenditures", CASHFLOW, UNIT_USD, DURATION,
        ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
        sign=SIGN_ABS, description="Stored as a positive magnitude (cash outflow).",
    ),
    CanonicalField(
        "depreciation_amortization", "Depreciation & Amortization", CASHFLOW, UNIT_USD, DURATION,
        # A filing's total, else its depreciation alone. A filing that tags its depreciation and its amortization of
        # intangibles on lines of their own, with no total that can hold them, has the two read as one
        # DepreciationAndAmortization (AbbVie's FY2025: $8.139B, not its $0.762B of depreciation), and a "total" no
        # larger than that amortization is its depreciation line (CME's, EME's), as is one the filings show to be it
        # (HUM's below its depreciation, MRSH's beside an earlier 10-K's total) (``xbrl_parser._depreciation_combined``,
        # BUG-170, BUG-274). With no total, a line the filing shows to hold the depreciation and that amortization is
        # read as the D&A (WDAY's OtherDepreciationAndAmortization), and one it shows to be the amortization line
        # beside the depreciation is added to it (FLEX's; MTD's AmortizationOfDeferredCharges)
        # (``xbrl_parser._da_other_lines``, BUG-276). A figure below zero is no D&A: set aside, or read by magnitude
        # where a later filing shows its filing tagged the sign flipped (``xbrl_parser._da_signs_read``, BUG-439).
        ("DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
         "DepreciationAmortizationAndOther", "DepreciationAndAmortization", "Depreciation"),
        description="Depreciation and amortization: the filing's total, else its depreciation and its amortization of "
                    "intangibles where it tags them apart.",
    ),
    CanonicalField(
        "stock_based_comp", "Stock-Based Compensation", CASHFLOW, UNIT_USD, DURATION,
        ("ShareBasedCompensation",),
    ),
    CanonicalField(
        "dividends_paid", "Dividends Paid", CASHFLOW, UNIT_USD, DURATION,
        ("PaymentsOfDividends", "PaymentsOfDividendsCommonStock"),
        sign=SIGN_ABS, description="Stored as a positive magnitude (cash outflow).",
    ),
    CanonicalField(
        "share_repurchases", "Share Repurchases", CASHFLOW, UNIT_USD, DURATION,
        ("PaymentsForRepurchaseOfCommonStock", "PaymentsForRepurchaseOfEquity"),
        sign=SIGN_ABS, description="Stored as a positive magnitude (cash outflow).",
    ),
    CanonicalField(
        "debt_issued", "Long-Term Debt Issued", CASHFLOW, UNIT_USD, DURATION,
        ("ProceedsFromIssuanceOfLongTermDebt",),
    ),
    CanonicalField(
        "debt_repaid", "Long-Term Debt Repaid", CASHFLOW, UNIT_USD, DURATION,
        ("RepaymentsOfLongTermDebt",),
        sign=SIGN_ABS, description="Stored as a positive magnitude (cash outflow).",
    ),
    CanonicalField(
        "net_change_in_cash", "Net Change in Cash", CASHFLOW, UNIT_USD, DURATION,
        (
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
            "PeriodIncreaseDecreaseIncludingExchangeRateEffect",
            "CashAndCashEquivalentsPeriodIncreaseDecrease",
        ),
        description="Reported total net change in cash (restricted-cash-inclusive, "
                    "incl. FX); basis for the cash-flow internal-consistency check.",
    ),
    CanonicalField(
        "fx_effect_on_cash", "FX Effect on Cash", CASHFLOW, UNIT_USD, DURATION,
        (
            "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
            "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
            "IncludingDisposalGroupAndDiscontinuedOperations",
            "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
            "DisposalGroupIncludingDiscontinuedOperations",
            "EffectOfExchangeRateOnCashAndCashEquivalents",
            "EffectOfExchangeRateOnCashAndCashEquivalentsContinuingOperations",
        ),
    ),
    CanonicalField(
        "cash_from_discontinued_operations", "Cash Flow from Discontinued Operations",
        CASHFLOW, UNIT_USD, DURATION,
        ("NetCashProvidedByUsedInDiscontinuedOperations",),
        description="Net cash flow from discontinued operations; when only the split "
                    "operating/investing/financing components are filed, this is derived "
                    "as their sum. Included in the cash-flow consistency check.",
    ),
    CanonicalField(
        "discontinued_operating_cash_flow", "Discontinued Operations — Operating Cash Flow",
        CASHFLOW, UNIT_USD, DURATION,
        ("CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations",),
    ),
    CanonicalField(
        "discontinued_investing_cash_flow", "Discontinued Operations — Investing Cash Flow",
        CASHFLOW, UNIT_USD, DURATION,
        ("CashProvidedByUsedInInvestingActivitiesDiscontinuedOperations",),
    ),
    CanonicalField(
        "discontinued_financing_cash_flow", "Discontinued Operations — Financing Cash Flow",
        CASHFLOW, UNIT_USD, DURATION,
        ("CashProvidedByUsedInFinancingActivitiesDiscontinuedOperations",),
    ),

    # ---------------- Shares ----------------
    CanonicalField(
        "shares_outstanding", "Shares Outstanding", SHARES, UNIT_SHARES, INSTANT,
        ("CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding"),
    ),
    # As with EPS, the combined count fills both fields when the separate one is absent.
    CanonicalField(
        "weighted_avg_shares_basic", "Weighted Avg Shares (Basic)", SHARES, UNIT_SHARES, DURATION,
        ("WeightedAverageNumberOfSharesOutstandingBasic",
         "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
    ),
    CanonicalField(
        "weighted_avg_shares_diluted", "Weighted Avg Shares (Diluted)", SHARES, UNIT_SHARES, DURATION,
        ("WeightedAverageNumberOfDilutedSharesOutstanding",
         "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"),
    ),

    # ---------------- Operating long-tail (general) ----------------
    CanonicalField(
        "interest_income", "Interest Income", INCOME, UNIT_USD, DURATION,
        ("InterestIncomeExpenseNet", "InterestAndDividendIncomeOperating", "InterestIncomeOperating"),
    ),
    CanonicalField(
        "comprehensive_income", "Comprehensive Income", INCOME, UNIT_USD, DURATION,
        ("ComprehensiveIncomeNetOfTax",),
    ),
    CanonicalField(
        "restructuring", "Restructuring Charges", INCOME, UNIT_USD, DURATION,
        ("RestructuringCharges",),
    ),
    CanonicalField(
        "impairment", "Impairment Charges", INCOME, UNIT_USD, DURATION,
        ("ImpairmentOfLongLivedAssetsHeldForUse", "GoodwillImpairmentLoss"),
    ),
    CanonicalField(
        "deferred_revenue", "Deferred Revenue (Current)", BALANCE, UNIT_USD, INSTANT,
        ("ContractWithCustomerLiabilityCurrent", "DeferredRevenueCurrent"),
    ),
    CanonicalField(
        "operating_lease_liability", "Operating Lease Liability", BALANCE, UNIT_USD, INSTANT,
        ("OperatingLeaseLiabilityNoncurrent", "OperatingLeaseLiability"),
    ),
    CanonicalField(
        "finance_lease_liability", "Finance Lease Liability", BALANCE, UNIT_USD, INSTANT,
        ("FinanceLeaseLiabilityNoncurrent", "FinanceLeaseLiability"),
    ),
    CanonicalField(
        "minority_interest", "Non-Controlling Interest", BALANCE, UNIT_USD, INSTANT,
        ("MinorityInterest",),
    ),
    CanonicalField(
        "preferred_equity", "Preferred Stock", BALANCE, UNIT_USD, INSTANT,
        ("PreferredStockValue", "PreferredStockValueOutstanding"),
    ),
    CanonicalField(
        "acquisitions", "Acquisitions (net of cash)", CASHFLOW, UNIT_USD, DURATION,
        ("PaymentsToAcquireBusinessesNetOfCashAcquired",),
        sign=SIGN_NET, description="Stored as paid: negative where the cash acquired exceeds the price.",
    ),

    # ---------------- Bank-specific ----------------
    CanonicalField(
        "net_interest_income", "Net Interest Income", INCOME, UNIT_USD, DURATION,
        ("InterestIncomeExpenseNet", "InterestIncomeExpenseAfterProvisionForLoanLoss"),
        sectors=(BANK,),
    ),
    CanonicalField(
        "interest_income_total", "Total Interest Income", INCOME, UNIT_USD, DURATION,
        ("InterestAndDividendIncomeOperating", "InterestAndFeeIncomeLoansAndLeases",
         "InterestIncomeOperating"),
        sectors=(BANK,),
    ),
    CanonicalField(
        "noninterest_income", "Noninterest Income", INCOME, UNIT_USD, DURATION,
        # Not the total net of interest expense, which holds the net interest income (BUG-099).
        ("NoninterestIncome",),
        sectors=(BANK,),
    ),
    CanonicalField(
        "noninterest_expense", "Noninterest Expense", INCOME, UNIT_USD, DURATION,
        ("NoninterestExpense",),
        sectors=(BANK,),
    ),
    CanonicalField(
        "provision_for_credit_losses", "Provision for Credit Losses", INCOME, UNIT_USD, DURATION,
        ("ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanAndLeaseLosses",
         "ProvisionForLoanLossesExpensed", "ProvisionForCreditLossExpenseReversal",
         "ProvisionForDoubtfulAccounts"),
        sectors=(BANK,),
    ),
    CanonicalField(
        "total_deposits", "Total Deposits", BALANCE, UNIT_USD, INSTANT,
        ("Deposits", "InterestBearingDepositLiabilities", "DepositsTotal"),
        sectors=(BANK,),
    ),
    CanonicalField(
        "total_loans", "Total Loans & Leases (Net)", BALANCE, UNIT_USD, INSTANT,
        ("LoansAndLeasesReceivableNetReportedAmount",
         "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss",
         "NotesReceivableNet"),
        sectors=(BANK,),
    ),

    # ---------------- Insurance-specific ----------------
    CanonicalField(
        "premiums_earned", "Premiums Earned", INCOME, UNIT_USD, DURATION,
        ("PremiumsEarnedNet", "PremiumsEarnedNetPropertyAndCasualty",
         "PremiumsEarnedNetLife"),
        sectors=(INSURANCE,),
    ),
    CanonicalField(
        "claims_incurred", "Claims & Benefits Incurred", INCOME, UNIT_USD, DURATION,
        ("PolicyholderBenefitsAndClaimsIncurredNet",
         "PolicyholderBenefitsAndClaimsIncurredGross",
         "LiabilityForClaimsAndClaimsAdjustmentExpenseIncurredClaims1"),
        sectors=(INSURANCE,),
    ),
    CanonicalField(
        "benefits_and_expenses", "Total Benefits, Losses & Expenses", INCOME, UNIT_USD, DURATION,
        ("BenefitsLossesAndExpenses",),
        sectors=(INSURANCE,),
    ),
    CanonicalField(
        "claims_reserve", "Loss & Claim Reserves", BALANCE, UNIT_USD, INSTANT,
        ("LiabilityForClaimsAndClaimsAdjustmentExpense",
         "LiabilityForFuturePolicyBenefits"),
        sectors=(INSURANCE,),
    ),
    CanonicalField(
        "deferred_acquisition_costs", "Deferred Acquisition Costs", BALANCE, UNIT_USD, INSTANT,
        ("DeferredPolicyAcquisitionCosts", "DeferredPolicyAcquisitionCostsAndPresentValueOfFutureInsuranceProfitsNet"),
        sectors=(INSURANCE,),
    ),
    CanonicalField(
        "total_investments", "Total Investments", BALANCE, UNIT_USD, INSTANT,
        ("Investments", "MarketableSecuritiesNoncurrent", "LongTermInvestments"),
        sectors=(INSURANCE,),
    ),

    # ---------------- REIT-specific ----------------
    CanonicalField(
        "rental_revenue", "Rental Revenue", INCOME, UNIT_USD, DURATION,
        ("OperatingLeaseLeaseIncome", "RealEstateRevenueNet", "OperatingLeasesIncomeStatementLeaseRevenue"),
        sectors=(REIT,),
    ),
    CanonicalField(
        "real_estate_net", "Real Estate (Net)", BALANCE, UNIT_USD, INSTANT,
        ("RealEstateInvestmentPropertyNet",),
        sectors=(REIT,),
    ),
    CanonicalField(
        "real_estate_gross", "Real Estate (Gross)", BALANCE, UNIT_USD, INSTANT,
        ("RealEstateInvestmentPropertyAtCost",),
        sectors=(REIT,),
    ),
)

# key -> CanonicalField
CANONICAL_BY_KEY: Dict[str, CanonicalField] = {f.key: f for f in CANONICAL_FIELDS}

# Every raw XBRL tag the registry already maps to a canonical field. Authoritative
# "what we know about" set — used to detect unmapped (new/variant) tags so taxonomy
# evolution never silently drops data.
ALL_MAPPED_TAGS: frozenset = frozenset(
    tag for field in CANONICAL_FIELDS for tag in field.tags
)
