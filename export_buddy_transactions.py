#!/usr/bin/env python3
"""
Export Buddy Budget SQLite database to clean CSV format with currency conversion.

Reads transactions from buddy.sqlite and exports them to buddy_clean.csv
with proper date formatting, amount signs, category information, and automatic
conversion to EUR using real-time exchange rates from the Frankfurter API.
"""

import sqlite3
import csv
import datetime
import os
import sys
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from collections import defaultdict

# Configuration
DB_PATH = 'buddy.sqlite'
OUTPUT_CSV = 'buddy_clean.csv'
APPLE_EPOCH_OFFSET = 978307200  # Seconds between Unix epoch (1970-01-01) and Apple epoch (2001-01-01)
TARGET_CURRENCY = 'EUR'
API_BASE_URL = 'https://api.frankfurter.dev/v1'
API_TIMEOUT_SECONDS = 5
MAX_RETRIES = 2
FALLBACK_BGN_TO_EUR = 1.9558  # Fallback rate if API fails (EUR→BGN)
ENABLE_CURRENCY_CONVERSION = True  # Feature flag


def convert_apple_timestamp(apple_timestamp):
    """
    Convert Apple Core Data timestamp to YYYY-MM-DD format.

    Args:
        apple_timestamp: Float timestamp from Apple Core Data (seconds since 2001-01-01)

    Returns:
        String date in YYYY-MM-DD format
    """
    unix_timestamp = apple_timestamp + APPLE_EPOCH_OFFSET
    dt = datetime.datetime.fromtimestamp(unix_timestamp, tz=datetime.timezone.utc)
    return dt.strftime('%Y-%m-%d')


def transform_amount(amount, transaction_type):
    """
    Transform amount based on transaction type.

    Args:
        amount: Float amount value
        transaction_type: String 'expense' or 'income'

    Returns:
        Float amount with correct sign:
        - expense: negative
        - income: positive
    """
    if transaction_type == 'expense':
        return -abs(amount)
    else:
        return abs(amount)


def _retry_or_fail(from_currency, to_currency, date, retry_count, error_msg, status):
    """Helper to handle retry logic with exponential backoff."""
    if retry_count < MAX_RETRIES:
        time.sleep(2 ** retry_count)  # Exponential backoff: 1s, 2s
        return fetch_exchange_rate(from_currency, to_currency, date, retry_count + 1)
    else:
        print(f"Warning: {error_msg}", file=sys.stderr)
        return (None, status)


def fetch_exchange_rate(from_currency, to_currency, date, retry_count=0):
    """
    Fetch exchange rate from Frankfurter API for specific date.

    Args:
        from_currency: Source currency code (e.g., 'BGN')
        to_currency: Target currency code (e.g., 'EUR')
        date: Date string in YYYY-MM-DD format
        retry_count: Current retry attempt (internal use)

    Returns:
        tuple: (rate: float | None, status: str)
        - rate: Exchange rate or None if failed
        - status: 'success' | 'failed' | 'invalid_currency' | 'network_error'
    """
    url = f"{API_BASE_URL}/{date}?base={from_currency}&symbols={to_currency}"

    try:
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'BuddyBudgetExporter/1.0')

        with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode('utf-8'))

            # Response format: {"amount": 1.0, "base": "BGN", "date": "2025-01-27", "rates": {"EUR": 0.5113}}
            if 'rates' in data and to_currency in data['rates']:
                rate = data['rates'][to_currency]  # Direct rate: 1 BGN = 0.5113 EUR
                return (rate, 'success')
            else:
                return (None, 'invalid_currency')

    except urllib.error.HTTPError as e:
        if e.code == 404:
            # Date or currency not found
            print(f"Warning: Invalid date or currency: {from_currency} on {date}", file=sys.stderr)
            return (None, 'invalid_currency')
        elif e.code >= 500:
            # Server error - retry
            return _retry_or_fail(
                from_currency, to_currency, date, retry_count,
                f"API server error after {MAX_RETRIES} retries for {from_currency} on {date}",
                'failed'
            )
        else:
            print(f"Warning: HTTP error {e.code} fetching rate for {from_currency} on {date}", file=sys.stderr)
            return (None, 'failed')

    except urllib.error.URLError as e:
        # Network error - retry
        return _retry_or_fail(
            from_currency, to_currency, date, retry_count,
            f"Network error after {MAX_RETRIES} retries for {from_currency} on {date}: {e.reason}",
            'network_error'
        )

    except (json.JSONDecodeError, KeyError) as e:
        print(f"Warning: Invalid API response for {from_currency} on {date}: {e}", file=sys.stderr)
        return (None, 'failed')

    except Exception as e:
        print(f"Warning: Unexpected error fetching rate for {from_currency} on {date}: {e}", file=sys.stderr)
        return (None, 'failed')


def convert_to_eur(amount, from_currency, date, rate_cache):
    """
    Convert amount to EUR using cached or fetched exchange rate.

    Args:
        amount: Unsigned amount in original currency
        from_currency: Source currency code
        date: Transaction date (YYYY-MM-DD)
        rate_cache: Dictionary of cached rates

    Returns:
        tuple: (converted_amount, rate, status)
        - converted_amount: Amount in EUR
        - rate: Exchange rate used
        - status: 'success' | 'fallback' | 'skipped'
    """
    # Skip if already in target currency
    if from_currency == TARGET_CURRENCY:
        return (amount, None, 'skipped')

    # Build cache key
    cache_key = f"{from_currency}_{date}"

    # Check cache
    if cache_key in rate_cache:
        rate = rate_cache[cache_key]
        return (amount * rate, rate, 'success')

    # Fetch rate from API
    rate, status = fetch_exchange_rate(from_currency, TARGET_CURRENCY, date)

    if status == 'success' and rate is not None:
        # Cache the rate
        rate_cache[cache_key] = rate
        return (amount * rate, rate, 'success')
    else:
        # Use fallback rate (BGN to EUR, e.g., 0.5113)
        rate = 1.0 / FALLBACK_BGN_TO_EUR  # Convert inverted rate to direct rate
        rate_cache[cache_key] = rate  # Cache fallback too
        return (amount * rate, rate, 'fallback')


def export_transactions():
    """
    Main export function.

    Reads transactions from buddy.sqlite, transforms data, converts currencies to EUR,
    and writes to buddy_clean.csv. Prints summary statistics on completion including
    currency conversion statistics.

    Non-EUR transactions are converted using historical exchange rates from the
    Frankfurter API (European Central Bank data). If conversion fails, original
    amounts are preserved with a failure status.
    """
    # Check if database exists
    if not os.path.exists(DB_PATH):
        print(f"Error: Database file '{DB_PATH}' not found.", file=sys.stderr)
        sys.exit(1)

    try:
        # Connect to database
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # Query transactions with category information
        query = """
            SELECT
                t.ZDATE,
                t.ZAMOUNT,
                t.ZTRACKEDCURRENCY,
                t.ZTRANSACTIONTYPE,
                t.ZTITLE,
                c.ZNAME,
                c.ZHEADCATEGORYNAME,
                t.ZUUID
            FROM ZTRANSACTIONMODEL t
            LEFT JOIN ZCATEGORYMODEL c ON t.ZCATEGORY = c.Z_PK
            WHERE t.ZREMOVED = 0
            ORDER BY t.ZDATE ASC
        """

        cursor.execute(query)
        rows = cursor.fetchall()

        if not rows:
            print("Warning: No transactions found in database.", file=sys.stderr)
            conn.close()
            sys.exit(1)

        # Prepare data for CSV and statistics
        csv_rows = []
        stats = {
            'total_count': 0,
            'by_currency': defaultdict(lambda: {'count': 0, 'expenses': 0.0, 'expense_count': 0, 'income': 0.0, 'income_count': 0}),
            'by_type': defaultdict(lambda: {'count': 0, 'total': 0.0}),
            'dates': []
        }

        # Currency conversion cache
        rate_cache = {}

        # Transform each row
        for row in rows:
            zdate, zamount, currency, trans_type, title, category_name, category_group, uuid = row

            # Convert date
            date_str = convert_apple_timestamp(zdate)

            # Transform amount
            amount = transform_amount(zamount, trans_type)

            # Currency conversion
            original_amount = amount
            original_currency = currency

            if ENABLE_CURRENCY_CONVERSION and currency != TARGET_CURRENCY:
                # Convert unsigned amount, then re-apply sign
                unsigned_amount = abs(zamount)
                converted_unsigned, exchange_rate, conv_status = convert_to_eur(
                    unsigned_amount,
                    currency,
                    date_str,
                    rate_cache
                )

                # Apply sign based on transaction type
                amount = transform_amount(converted_unsigned, trans_type)
                currency = TARGET_CURRENCY
            else:
                exchange_rate = None
                conv_status = 'skipped' if currency == TARGET_CURRENCY else 'no_conversion'

            # Build CSV row
            csv_row = (
                date_str,
                amount,  # Now in EUR (or original if failed)
                currency,  # Now 'EUR' (or original if failed)
                trans_type,
                title or '',
                category_name or '',
                category_group or '',
                uuid or '',
                original_amount,  # Preserve original
                original_currency,  # Preserve original
                f"{exchange_rate:.6f}" if exchange_rate else '',  # Exchange rate
                conv_status  # Conversion status
            )
            csv_rows.append(csv_row)

            # Collect statistics
            stats['total_count'] += 1
            stats['dates'].append(date_str)
            stats['by_type'][trans_type]['count'] += 1
            stats['by_type'][trans_type]['total'] += amount

            currency_stats = stats['by_currency'][currency]
            currency_stats['count'] += 1
            if trans_type == 'expense':
                currency_stats['expenses'] += amount
                currency_stats['expense_count'] += 1
            else:
                currency_stats['income'] += amount
                currency_stats['income_count'] += 1

        conn.close()

        # Write to CSV with atomic operation
        temp_file = OUTPUT_CSV + '.tmp'
        try:
            with open(temp_file, 'w', newline='', encoding='utf-8') as csvfile:
                writer = csv.writer(csvfile)

                # Write header
                writer.writerow([
                    'date', 'amount', 'currency', 'type', 'note', 'category',
                    'category_group', 'uuid', 'original_amount', 'original_currency',
                    'exchange_rate', 'conversion_status'
                ])

                # Write data rows
                for row in csv_rows:
                    writer.writerow(row)

            # Atomic replace
            os.replace(temp_file, OUTPUT_CSV)

        except IOError as e:
            # Clean up temp file on error
            if os.path.exists(temp_file):
                os.remove(temp_file)
            raise e

        # Print summary statistics
        print("\n=== Export Summary ===")
        print(f"Total transactions: {stats['total_count']}")

        # Date range
        if stats['dates']:
            dates_sorted = sorted(stats['dates'])
            print(f"Date range: {dates_sorted[0]} to {dates_sorted[-1]}")

        # Currency breakdown
        print("\nCurrency Breakdown:")
        overall_net = 0.0
        for currency in sorted(stats['by_currency'].keys()):
            curr_stats = stats['by_currency'][currency]
            net = curr_stats['expenses'] + curr_stats['income']
            overall_net += net

            print(f"  {currency}: {curr_stats['count']} transactions")
            print(f"    Expenses: {curr_stats['expenses']:,.2f} ({curr_stats['expense_count']} transactions)")
            print(f"    Income: +{curr_stats['income']:,.2f} ({curr_stats['income_count']} transactions)")
            print(f"    Net: {net:+,.2f}")

        # Transaction type summary
        print("\nTransaction Type Summary:")
        for trans_type in sorted(stats['by_type'].keys()):
            type_stats = stats['by_type'][trans_type]
            print(f"  {trans_type}: {type_stats['count']} transactions, total: {type_stats['total']:,.2f}")

        print(f"\nOverall Net: {overall_net:+,.2f}")
        print(f"Output written to: {OUTPUT_CSV}")

    except sqlite3.Error as e:
        print(f"Database error: {e}", file=sys.stderr)
        sys.exit(1)
    except IOError as e:
        print(f"File I/O error: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Unexpected error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    export_transactions()
