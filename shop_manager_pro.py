#!/usr/bin/env python3
"""
Shop Manager Pro
----------------
Desktop business app written in Python (Tkinter GUI + SQLite database).
Works offline on Windows, Linux and macOS.

Tracks: BUY and SELL, goods, quantity, price per unit, total, spent,
paid, remaining (debt), seller name, stock, profit, payments, notes.

Run:  python shop_manager_pro.py
"""

import csv
import os
import sqlite3
import sys
from datetime import datetime

import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "shop_manager.db")
CURRENCY = "RWF"


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def money(value):
    return f"{value:,.0f}"


def qty_text(value):
    return f"{value:g}"


def parse_number(text, field_name, allow_zero=True):
    try:
        value = float(str(text).replace(",", "").strip() or 0)
    except ValueError:
        raise ValueError(f"{field_name} must be a number.")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{field_name} is not valid.")
    return value


# ----------------------------------------------------------------------------
# Database layer
# ----------------------------------------------------------------------------
class Database:
    def __init__(self, path=DB_PATH):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._create_tables()

    def _create_tables(self):
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS goods (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                name     TEXT UNIQUE NOT NULL,
                stock    REAL NOT NULL DEFAULT 0,
                avg_cost REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                date        TEXT NOT NULL,
                kind        TEXT NOT NULL CHECK (kind IN ('BUY', 'SELL')),
                goods       TEXT NOT NULL,
                quantity    REAL NOT NULL,
                unit_price  REAL NOT NULL,
                total       REAL NOT NULL,
                paid        REAL NOT NULL DEFAULT 0,
                remaining   REAL NOT NULL DEFAULT 0,
                seller_name TEXT,
                cost        REAL NOT NULL DEFAULT 0,
                profit      REAL NOT NULL DEFAULT 0,
                note        TEXT
            );
            """
        )
        self.conn.commit()

    # --- transactions -------------------------------------------------------
    def add_transaction(self, kind, goods, qty, unit_price, paid,
                        seller_name="", note="", date=None):
        goods = goods.strip()
        if not goods:
            raise ValueError("Enter the goods name.")
        if qty <= 0:
            raise ValueError("Quantity must be greater than 0.")
        total = qty * unit_price
        if paid < 0 or paid > total:
            raise ValueError("Paid amount must be between 0 and the total.")
        remaining = total - paid
        date = date or datetime.now().strftime("%Y-%m-%d %H:%M")

        cur = self.conn.cursor()
        try:
            row = cur.execute(
                "SELECT stock, avg_cost FROM goods WHERE name = ?", (goods,)
            ).fetchone()
            old_stock = row["stock"] if row else 0.0
            old_avg = row["avg_cost"] if row else 0.0

            cost = 0.0
            profit = 0.0
            if kind == "BUY":
                # Weighted average cost of everything in stock
                new_stock = old_stock + qty
                new_avg = ((old_stock * old_avg) + (qty * unit_price)) / new_stock
                self._save_goods(cur, goods, new_stock, new_avg)
            else:  # SELL
                if old_stock < qty:
                    raise ValueError(
                        f"Not enough stock for '{goods}'. "
                        f"Available: {qty_text(old_stock)}"
                    )
                cost = old_avg * qty
                profit = total - cost
                self._save_goods(cur, goods, old_stock - qty, old_avg)

            cur.execute(
                """INSERT INTO transactions
                   (date, kind, goods, quantity, unit_price, total, paid,
                    remaining, seller_name, cost, profit, note)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (date, kind, goods, qty, unit_price, total, paid, remaining,
                 seller_name.strip(), cost, profit, note.strip()),
            )
            self.conn.commit()
            return cur.lastrowid
        except Exception:
            self.conn.rollback()
            raise

    def add_payment(self, tx_id, amount):
        row = self.conn.execute(
            "SELECT remaining FROM transactions WHERE id = ?", (tx_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Transaction not found.")
        if amount <= 0 or amount > row["remaining"]:
            raise ValueError(
                f"Payment must be more than 0 and at most {money(row['remaining'])}."
            )
        self.conn.execute(
            """UPDATE transactions
               SET paid = paid + ?, remaining = remaining - ?
               WHERE id = ?""",
            (amount, amount, tx_id),
        )
        self.conn.commit()

    def delete_transaction(self, tx_id):
        cur = self.conn.cursor()
        try:
            row = cur.execute(
                "SELECT * FROM transactions WHERE id = ?", (tx_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Transaction not found.")
            g = cur.execute(
                "SELECT stock, avg_cost FROM goods WHERE name = ?", (row["goods"],)
            ).fetchone()
            stock = g["stock"] if g else 0.0
            avg = g["avg_cost"] if g else 0.0

            if row["kind"] == "BUY":
                left = stock - row["quantity"]
                if left < -1e-9:
                    raise ValueError(
                        "Cannot delete this purchase: some of these goods were already sold."
                    )
                # Reverse the weighted average
                new_avg = avg
                if left > 1e-9:
                    new_avg = (stock * avg - row["total"]) / left
                self._save_goods(cur, row["goods"], max(left, 0), new_avg)
            else:  # SELL: put the goods back in stock
                self._save_goods(cur, row["goods"], stock + row["quantity"], avg)

            cur.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def list_transactions(self, search="", kind="ALL"):
        sql = ("SELECT * FROM transactions "
               "WHERE (goods LIKE ? OR seller_name LIKE ? OR note LIKE ?)")
        params = [f"%{search}%"] * 3
        if kind != "ALL":
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC"
        return self.conn.execute(sql, params).fetchall()

    def all_transactions(self):
        return self.conn.execute("SELECT * FROM transactions ORDER BY id").fetchall()

    # --- goods / stock ------------------------------------------------------
    def goods_summary(self):
        return self.conn.execute(
            """
            SELECT g.name, g.stock, g.avg_cost,
                   COALESCE((SELECT SUM(quantity) FROM transactions t
                             WHERE t.goods = g.name AND t.kind = 'SELL'), 0) AS sold_qty,
                   COALESCE((SELECT SUM(total) FROM transactions t
                             WHERE t.goods = g.name AND t.kind = 'SELL'), 0) AS sales,
                   COALESCE((SELECT SUM(profit) FROM transactions t
                             WHERE t.goods = g.name AND t.kind = 'SELL'), 0) AS profit
            FROM goods g
            ORDER BY g.name
            """
        ).fetchall()

    @staticmethod
    def _save_goods(cur, name, stock, avg_cost):
        cur.execute(
            """INSERT INTO goods (name, stock, avg_cost) VALUES (?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET stock = excluded.stock,
                                               avg_cost = excluded.avg_cost""",
            (name, stock, avg_cost),
        )

    # --- totals -------------------------------------------------------------
    def totals(self):
        row = self.conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN kind = 'BUY'  THEN total END), 0) AS spent,
              COALESCE(SUM(CASE WHEN kind = 'SELL' THEN total END), 0) AS sales,
              COALESCE(SUM(CASE WHEN kind = 'SELL' THEN profit END), 0) AS profit,
              COALESCE(SUM(CASE WHEN kind = 'BUY'  THEN paid END), 0) AS paid_to_sellers,
              COALESCE(SUM(CASE WHEN kind = 'BUY'  THEN remaining END), 0) AS owe_sellers,
              COALESCE(SUM(CASE WHEN kind = 'SELL' THEN paid END), 0) AS received,
              COALESCE(SUM(CASE WHEN kind = 'SELL' THEN remaining END), 0) AS customers_owe,
              COALESCE((SELECT SUM(stock * avg_cost) FROM goods), 0) AS stock_value
            FROM transactions
            """
        ).fetchone()
        return dict(row)

    # --- backup -------------------------------------------------------------
    def backup_to(self, path):
        dest = sqlite3.connect(path)
        try:
            self.conn.backup(dest)
        finally:
            dest.close()


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------
class ShopApp(tk.Tk):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.title("Shop Manager Pro")
        self.geometry("1150x680")
        self.minsize(980, 580)
        self._setup_style()

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(8, 0))

        self.tab_tx = ttk.Frame(self.notebook, padding=6)
        self.tab_stock = ttk.Frame(self.notebook, padding=6)
        self.tab_sum = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_tx, text="  Buy / Sell  ")
        self.notebook.add(self.tab_stock, text="  Stock  ")
        self.notebook.add(self.tab_sum, text="  Summary & Profit  ")

        self.status = tk.StringVar(value="Ready")
        ttk.Label(self, textvariable=self.status, anchor="w",
                  relief="sunken", padding=(8, 2)).pack(fill="x", side="bottom")

        self._build_transactions_tab()
        self._build_stock_tab()
        self._build_summary_tab()
        self.refresh_all()

    # --- styling ------------------------------------------------------------
    def _setup_style(self):
        style = ttk.Style(self)
        for theme in ("clam", "vista", "aqua"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Title.TLabel", font=("Helvetica", 13, "bold"))
        style.configure("Big.TLabel", font=("Helvetica", 12, "bold"))
        style.configure("Accent.TButton", font=("Helvetica", 10, "bold"))

    # --- Buy / Sell tab ----------------------------------------------------
    def _build_transactions_tab(self):
        form = ttk.LabelFrame(self.tab_tx, text="New entry", padding=10)
        form.pack(fill="x")

        self.v_kind = tk.StringVar(value="SELL")
        self.v_goods = tk.StringVar()
        self.v_qty = tk.StringVar()
        self.v_price = tk.StringVar()
        self.v_paid = tk.StringVar()
        self.v_seller = tk.StringVar()
        self.v_note = tk.StringVar()
        self.v_total = tk.StringVar(value=f"Total: 0 {CURRENCY}")
        self.v_remaining = tk.StringVar(value=f"Remaining: 0 {CURRENCY}")

        ttk.Label(form, text="Type").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        ttk.Combobox(form, textvariable=self.v_kind, values=["BUY", "SELL"],
                     state="readonly", width=10).grid(row=1, column=0, sticky="we", padx=4)

        ttk.Label(form, text="Goods").grid(row=0, column=1, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_goods, width=24).grid(row=1, column=1, sticky="we", padx=4)

        ttk.Label(form, text="Seller name (supplier / customer)").grid(row=0, column=2, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_seller, width=26).grid(row=1, column=2, sticky="we", padx=4)

        ttk.Label(form, text="Quantity").grid(row=2, column=0, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_qty, width=10).grid(row=3, column=0, sticky="we", padx=4)

        ttk.Label(form, text="Price per unit").grid(row=2, column=1, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_price, width=24).grid(row=3, column=1, sticky="we", padx=4)

        ttk.Label(form, text="Paid now").grid(row=2, column=2, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_paid, width=26).grid(row=3, column=2, sticky="we", padx=4)

        ttk.Label(form, text="Note (anything you forgot)").grid(row=4, column=0, columnspan=3, sticky="w", padx=4, pady=4)
        ttk.Entry(form, textvariable=self.v_note).grid(row=5, column=0, columnspan=3, sticky="we", padx=4)

        totals = ttk.Frame(form)
        totals.grid(row=6, column=0, columnspan=3, sticky="we", pady=(8, 0))
        ttk.Label(totals, textvariable=self.v_total, style="Big.TLabel").pack(side="left", padx=6)
        ttk.Label(totals, textvariable=self.v_remaining, style="Big.TLabel").pack(side="left", padx=6)

        buttons = ttk.Frame(form)
        buttons.grid(row=7, column=0, columnspan=3, sticky="we", pady=(8, 0))
        ttk.Button(buttons, text="Save entry", style="Accent.TButton",
                   command=self.save_entry).pack(side="left", padx=4)
        ttk.Button(buttons, text="Clear", command=self.clear_form).pack(side="left", padx=4)
        ttk.Button(buttons, text="Record payment", command=self.record_payment).pack(side="left", padx=4)
        ttk.Button(buttons, text="Delete selected", command=self.delete_selected).pack(side="left", padx=4)

        for col in range(3):
            form.columnconfigure(col, weight=1)

        for var in (self.v_qty, self.v_price, self.v_paid):
            var.trace_add("write", lambda *_: self._update_totals())

        # Search and list
        bar = ttk.Frame(self.tab_tx)
        bar.pack(fill="x", pady=(8, 4))
        ttk.Label(bar, text="Search").pack(side="left", padx=4)
        self.v_search = tk.StringVar()
        self.v_search.trace_add("write", lambda *_: self.refresh_transactions())
        ttk.Entry(bar, textvariable=self.v_search, width=30).pack(side="left", padx=4)
        ttk.Label(bar, text="Show").pack(side="left", padx=(16, 4))
        self.v_filter = tk.StringVar(value="ALL")
        cb = ttk.Combobox(bar, textvariable=self.v_filter, values=["ALL", "BUY", "SELL"],
                          state="readonly", width=8)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_transactions())

        cols = ("id", "date", "type", "goods", "qty", "price", "total",
                "paid", "remaining", "seller", "profit", "note")
        wrap = ttk.Frame(self.tab_tx)
        wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        widths = {"id": 45, "date": 130, "type": 60, "goods": 130, "qty": 60,
                  "price": 80, "total": 90, "paid": 80, "remaining": 90,
                  "seller": 130, "profit": 90, "note": 180}
        headers = {"id": "ID", "date": "Date", "type": "Type", "goods": "Goods",
                   "qty": "Qty", "price": "Price", "total": "Total", "paid": "Paid",
                   "remaining": "Remaining", "seller": "Seller", "profit": "Profit",
                   "note": "Note"}
        for c in cols:
            self.tree.heading(c, text=headers[c])
            self.tree.column(c, width=widths[c], anchor="e" if c in
                             ("qty", "price", "total", "paid", "remaining", "profit", "id") else "w")
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("BUY", foreground="#1f4e79")
        self.tree.tag_configure("SELL", foreground="#1e7b34")

        self.tree.bind("<Delete>", lambda e: self.delete_selected())
        self.tree.bind("<BackSpace>", lambda e: self.delete_selected())

    def _update_totals(self):
        try:
            qty = parse_number(self.v_qty.get(), "Quantity")
            price = parse_number(self.v_price.get(), "Price")
            paid = parse_number(self.v_paid.get(), "Paid")
        except ValueError:
            self.v_total.set(f"Total: - {CURRENCY}")
            self.v_remaining.set(f"Remaining: - {CURRENCY}")
            return
        total = qty * price
        self.v_total.set(f"Total: {money(total)} {CURRENCY}")
        self.v_remaining.set(f"Remaining: {money(total - paid)} {CURRENCY}")

    def save_entry(self):
        try:
            qty = parse_number(self.v_qty.get(), "Quantity", allow_zero=False)
            price = parse_number(self.v_price.get(), "Price per unit")
            paid = parse_number(self.v_paid.get(), "Paid now")
            self.db.add_transaction(
                self.v_kind.get(), self.v_goods.get(), qty, price, paid,
                seller_name=self.v_seller.get(), note=self.v_note.get(),
            )
        except ValueError as err:
            messagebox.showerror("Cannot save", str(err), parent=self)
            return
        self.v_goods.set("")
        self.v_qty.set("")
        self.v_price.set("")
        self.v_paid.set("")
        self.v_note.set("")
        self.status.set("Entry saved.")
        self.refresh_all()

    def clear_form(self):
        for v in (self.v_goods, self.v_qty, self.v_price, self.v_paid,
                  self.v_seller, self.v_note):
            v.set("")

    def _selected_id(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Select a row", "Click a row in the list first.", parent=self)
            return None
        return int(self.tree.item(sel[0], "values")[0])

    def record_payment(self):
        tx_id = self._selected_id()
        if tx_id is None:
            return
        amount = simpledialog.askfloat("Record payment",
                                       "Amount paid now:", parent=self, minvalue=0.01)
        if amount is None:
            return
        try:
            self.db.add_payment(tx_id, amount)
        except ValueError as err:
            messagebox.showerror("Cannot record", str(err), parent=self)
            return
        self.status.set("Payment recorded.")
        self.refresh_all()

    def delete_selected(self):
        tx_id = self._selected_id()
        if tx_id is None:
            return
        if not messagebox.askyesno("Delete", "Delete this entry? Stock will be adjusted.", parent=self):
            return
        try:
            self.db.delete_transaction(tx_id)
        except ValueError as err:
            messagebox.showerror("Cannot delete", str(err), parent=self)
            return
        self.status.set("Entry deleted.")
        self.refresh_all()

    def refresh_transactions(self):
        self.tree.delete(*self.tree.get_children())
        for r in self.db.list_transactions(self.v_search.get(), self.v_filter.get()):
            self.tree.insert("", "end", tags=(r["kind"],), values=(
                r["id"], r["date"], r["kind"], r["goods"],
                qty_text(r["quantity"]), money(r["unit_price"]), money(r["total"]),
                money(r["paid"]), money(r["remaining"]), r["seller_name"] or "",
                money(r["profit"]) if r["kind"] == "SELL" else "-", r["note"] or "",
            ))

    # --- Stock tab ----------------------------------------------------------
    def _build_stock_tab(self):
        top = ttk.Frame(self.tab_stock)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="Stock and profit per goods", style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh_stock).pack(side="right")

        cols = ("goods", "stock", "avg_cost", "sold_qty", "sales", "profit")
        heads = {"goods": "Goods", "stock": "In stock", "avg_cost": "Avg cost / unit",
                 "sold_qty": "Sold qty", "sales": "Sales", "profit": "Profit"}
        self.stock_tree = ttk.Treeview(self.tab_stock, columns=cols, show="headings")
        for c in cols:
            self.stock_tree.heading(c, text=heads[c])
            self.stock_tree.column(c, width=160 if c == "goods" else 130,
                                   anchor="w" if c == "goods" else "e")
        self.stock_tree.pack(fill="both", expand=True)

    def refresh_stock(self):
        self.stock_tree.delete(*self.stock_tree.get_children())
        for r in self.db.goods_summary():
            self.stock_tree.insert("", "end", values=(
                r["name"], qty_text(r["stock"]), money(r["avg_cost"]),
                qty_text(r["sold_qty"]), money(r["sales"]), money(r["profit"]),
            ))

    # --- Summary tab --------------------------------------------------------
    def _build_summary_tab(self):
        self.sum_vars = {}
        grid = ttk.LabelFrame(self.tab_sum, text="Totals", padding=12)
        grid.pack(fill="x")
        items = [
            ("spent", "Total spent on goods (buying)"),
            ("sales", "Total sales"),
            ("profit", "Profit"),
            ("stock_value", "Value of stock now (at cost)"),
            ("paid_to_sellers", "Paid to sellers"),
            ("owe_sellers", "Still owe sellers"),
            ("received", "Received from customers"),
            ("customers_owe", "Customers still owe you"),
        ]
        for i, (key, label) in enumerate(items):
            r, c = divmod(i, 2)
            ttk.Label(grid, text=label).grid(row=r, column=c * 2, sticky="w", padx=12, pady=6)
            var = tk.StringVar(value="0")
            ttk.Label(grid, textvariable=var, style="Big.TLabel").grid(
                row=r, column=c * 2 + 1, sticky="e", padx=12, pady=6)
            self.sum_vars[key] = var
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        tools = ttk.LabelFrame(self.tab_sum, text="Tools", padding=12)
        tools.pack(fill="x", pady=12)
        ttk.Button(tools, text="Export all entries to CSV (Excel)",
                   command=self.export_csv).pack(side="left", padx=6)
        ttk.Button(tools, text="Backup database",
                   command=self.backup).pack(side="left", padx=6)
        ttk.Button(tools, text="Refresh", command=self.refresh_all).pack(side="left", padx=6)

    def refresh_summary(self):
        t = self.db.totals()
        for key, var in self.sum_vars.items():
            var.set(f"{money(t[key])} {CURRENCY}")

    def export_csv(self):
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".csv",
            initialfile=f"shop_entries_{datetime.now():%Y%m%d}.csv",
            filetypes=[("CSV file", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["ID", "Date", "Type", "Goods", "Quantity", "Price per unit",
                        "Total", "Paid", "Remaining", "Seller", "Cost", "Profit", "Note"])
            for r in self.db.all_transactions():
                w.writerow([r["id"], r["date"], r["kind"], r["goods"], r["quantity"],
                            r["unit_price"], r["total"], r["paid"], r["remaining"],
                            r["seller_name"], r["cost"], r["profit"], r["note"]])
        self.status.set(f"Exported to {path}")

    def backup(self):
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=".db",
            initialfile=f"shop_backup_{datetime.now():%Y%m%d_%H%M}.db",
            filetypes=[("Database backup", "*.db")])
        if not path:
            return
        self.db.backup_to(path)
        self.status.set(f"Backup saved to {path}")

    # --- refresh all --------------------------------------------------------
    def refresh_all(self):
        self.refresh_transactions()
        self.refresh_stock()
        self.refresh_summary()


def main():
    db = Database()
    app = ShopApp(db)
    app.mainloop()


if __name__ == "__main__":
    sys.exit(main())
