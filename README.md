# Buddy Budgeting CSV Export Tool

A Python tool for exporting your personal transaction data from the Buddy Budgeting app to CSV format. This script reads the app's SQLite database from your iPhone backup, giving you access to your own financial data for analysis, archiving, or migration to other tools.

This is not about bypassing any paywall - it's simply about accessing your own data from your own device backups.

## Getting the Database File

The script requires `buddy.sqlite` - the Buddy app's database file. Here's how to extract it:

1. **Backup your iPhone** I recommend using Finder for this. You just plug and play. Do not encrypt the backup.
2. **Extract/browse the backup files** I used [Open Backup Extractor](https://github.com/vgmoose/OpenBackupExtractor), exporting "Database" & "Others" in a dir of my choice.
3. **Search for `.sqlite` files** - From there, filter files by type and look for `.sqlite` ones.
4. **Identify the Buddy database** - find the file containing tables named `ZTRANSACTIONMODEL` and `ZCATEGORYMODEL`. You can also search by more generic words - "transaction", "category", etc. Let any agent write a script to spit out all table names in the extracted `.sqlite` files, as for me they were about 1200 files.
5. **Copy to script directory** - The file will most likely be with an encoded name - SHA1 or similar. Copy and paste it in the same dir as `export_buddy_transactions.py` and rename to `buddy.sqlite`.

## Required Database Structure

The script parses `buddy.sqlite` and expects the following tables:

### ZTRANSACTIONMODEL
Main transaction table containing:
- `ZDATE` - Transaction date (Apple Core Data timestamp)
- `ZAMOUNT` - Transaction amount
- `ZTRACKEDCURRENCY` - Currency code (e.g., BGN, EUR, USD)
- `ZTRANSACTIONTYPE` - Type: 'expense' or 'income'
- `ZTITLE` - Transaction description/note
- `ZCATEGORY` - Foreign key to ZCATEGORYMODEL
- `ZUUID` - Unique identifier
- `ZREMOVED` - Deletion flag (0 = active, 1 = deleted)

### ZCATEGORYMODEL
Category reference table containing:
- `Z_PK` - Primary key
- `ZNAME` - Category name
- `ZHEADCATEGORYNAME` - Parent category/group name

## Usage

```bash
python export_buddy_transactions.py
```

The script will generate `buddy_clean.csv` in the same directory with your exported transactions.

## Output

The generated CSV includes:
- Date, amount, currency
- Transaction type (expense/income)
- Category and category group
- Transaction notes/descriptions
- Original amounts and exchange rates (if currency conversion is used)
