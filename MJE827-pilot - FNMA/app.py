import streamlit as st
import pandas as pd
import numpy as np
from io import BytesIO
from typing import Dict, Tuple, Optional
import warnings
warnings.filterwarnings('ignore')

# Page configuration
st.set_page_config(
    page_title="MJE Reconciliation Tool",
    page_icon="chart_with_upwards_trend",
    layout="wide"
)

st.title("MJE Reconciliation - GL 114200 vs Credit Ops")
st.markdown("**Automated Monthly Reconciliation Tool for Controllers Accounting**")

# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

def validate_required_columns(df: pd.DataFrame, required_cols: list, file_name: str) -> Tuple[bool, list]:
    """Validate that required columns exist in dataframe."""
    missing = [col for col in required_cols if col not in df.columns]
    if missing:
        return False, missing
    return True, []

def create_audit_trail(
    synthetic_df: pd.DataFrame,
    synthetic_prepared: pd.DataFrame,
    current_transactions: pd.DataFrame,
    rollforward_df: pd.DataFrame,
    loan_id_col: str
) -> pd.DataFrame:
    """
    Create detailed audit trail showing data lineage for each loan.
    Tracks where each value comes from in the source files.
    """
    audit_trail = []

    for loan_id in rollforward_df[loan_id_col].unique():
        # Get data for this loan
        loan_synthetic = synthetic_prepared[synthetic_prepared[loan_id_col] == loan_id]
        loan_rollforward = rollforward_df[rollforward_df[loan_id_col] == loan_id].iloc[0] if len(rollforward_df[rollforward_df[loan_id_col] == loan_id]) > 0 else None

        if loan_rollforward is None:
            continue

        # Count transactions by type
        accrual_count = len(loan_synthetic[loan_synthetic['je_itm'].str.contains('Accrual Amount', case=False, na=False)])
        writeoff_count = len(loan_synthetic[loan_synthetic['je_itm'].str.contains('Write-off Amount', case=False, na=False)])

        audit_trail.append({
            loan_id_col: loan_id,
            'Total Transactions': len(loan_synthetic),
            'Accrual Transactions': accrual_count,
            'Write-off Transactions': writeoff_count,
            'Accruals Amount': loan_rollforward.get('Accruals', 0),
            'Write-offs Amount': loan_rollforward.get('Write-offs', 0),
            'Prior Adj GL Source': 'Prior Month Workpaper',
            'Credit Ops Source': 'Credit Ops File - Final Estimated Recoverable',
            'ASP Status': 'ASP' if loan_rollforward.get('is_ASP', False) else 'NON-ASP',
            'ASP Source': 'Calculate Servicer Receivable - ln_exp column'
        })

    return pd.DataFrame(audit_trail)

def create_transaction_detail(
    synthetic_prepared: pd.DataFrame,
    loan_id_col: str
) -> pd.DataFrame:
    """
    Create detailed transaction-level audit showing all source data.
    """
    detail_cols = [
        loan_id_col, 'actg_pr', 'bus_ev', 'actg_ev', 'je_itm',
        'jrnl_tran_amt', 'jrnl_drcn_type', 'DR/CR',
        'Accounting transaction Amount-114200', 'ln_exp', 'key'
    ]

    available_cols = [col for col in detail_cols if col in synthetic_prepared.columns]
    detail_df = synthetic_prepared[available_cols].copy()

    # Add classification
    detail_df['Transaction Type'] = detail_df['je_itm'].apply(
        lambda x: 'Accrual' if 'Accrual Amount' in str(x) else ('Write-off' if 'Write-off Amount' in str(x) else 'Other')
    )

    return detail_df

def create_reconciliation_summary(
    rollforward_df: pd.DataFrame,
    validation_summary: Dict,
    loan_id_col: str
) -> pd.DataFrame:
    """
    Create summary statistics for reconciliation audit.
    """
    # Calculate accrual components if available
    normal_accruals = rollforward_df['Normal Accruals'].sum() if 'Normal Accruals' in rollforward_df.columns else 0
    reversal_accruals = rollforward_df['Reversal Accruals'].sum() if 'Reversal Accruals' in rollforward_df.columns else 0
    net_accruals = rollforward_df['Accruals'].sum()

    summary_data = {
        'Metric': [
            'Total Loans Processed',
            'ASP Loans',
            'NON-ASP Loans',
            'Total Prior Adjusted GL',
            'Total Normal Accruals (New)',
            'Total Reversal Accruals',
            'Total Net Accruals',
            'Total Current Write-offs',
            'Total GL Balance',
            'Total Write-off NR',
            'Total Adjusted GL',
            'Total Credit Ops Estimate',
            'Net Difference',
            'Aggregate Tolerance',
            'Within Tolerance',
            'Loans Flagged for Review',
            'Flag Rate %'
        ],
        'Value': [
            len(rollforward_df),
            len(rollforward_df[rollforward_df['is_ASP'] == True]),
            len(rollforward_df[rollforward_df['is_ASP'] == False]),
            rollforward_df['Prior Adj GL'].sum(),
            normal_accruals,
            reversal_accruals,
            net_accruals,
            rollforward_df['Write-offs'].sum(),
            rollforward_df['GL Balance'].sum(),
            rollforward_df['Write-off NR'].sum(),
            validation_summary['Total Adjusted GL'],
            validation_summary['Total Credit Ops'],
            validation_summary['Aggregate Diff'],
            validation_summary['Aggregate Tolerance'],
            'Yes' if validation_summary['Aggregate Pass'] else 'No',
            validation_summary['Flagged Loans'],
            f"{(validation_summary['Flagged Loans'] / len(rollforward_df) * 100):.2f}%"
        ]
    }

    return pd.DataFrame(summary_data)

def prepare_synthetic_loans(synthetic_df: pd.DataFrame, posting_rules_df: pd.DataFrame) -> pd.DataFrame:
    """
    Prepare synthetic loans data:
    1. Create key = bus_ev + actg_ev + je_itm + jrnl_drcn_type
    2. Join with posting rules
    3. Sign transaction amounts based on CR/DR flag from posting rules
    """
    # Create composite key (remove spaces)
    synthetic_df['key'] = (
        synthetic_df['bus_ev'].astype(str).str.replace(' ', '') +
        synthetic_df['actg_ev'].astype(str).str.replace(' ', '') +
        synthetic_df['je_itm'].astype(str).str.replace(' ', '') +
        synthetic_df['jrnl_drcn_type'].astype(str).str.replace(' ', '')
    )

    # Posting rules has a 'key' column but it may have spaces - recreate it to match synthetic
    # Always recreate the key to ensure it matches the synthetic loans key format (no spaces)
    posting_rules_df = posting_rules_df.copy()
    posting_rules_df['key'] = (
        posting_rules_df['event'].astype(str).str.replace(' ', '') +
        posting_rules_df['app'].astype(str).str.replace(' ', '') +
        posting_rules_df['journalentryitem'].astype(str).str.replace(' ', '') +
        posting_rules_df['journaldirectiontype'].astype(str).str.replace(' ', '')
    )

    # Join with posting rules to get DR/CR flag
    merged = synthetic_df.merge(
        posting_rules_df[['key', 'DR/CR']],
        on='key',
        how='left'
    )

    # Sign the amounts ONLY based on DR/CR flag from posting rules
    # DR = positive (keeps amount as-is)
    # CR = negative (makes amount negative)
    # The posting rules mapping determines the accounting treatment

    merged['Accounting transaction Amount-114200'] = np.where(
        merged['DR/CR'] == 'DR',
        merged['jrnl_tran_amt'],
        np.where(
            merged['DR/CR'] == 'CR',
            -merged['jrnl_tran_amt'],
            np.nan  # If no match, set to NaN to identify unmapped transactions
        )
    )

    # Warn about unmapped transactions
    unmapped_count = merged['Accounting transaction Amount-114200'].isna().sum()
    if unmapped_count > 0:
        print(f"WARNING: {unmapped_count} transactions could not be mapped to posting rules")

    return merged

def aggregate_accruals_writeoffs(synthetic_prepared: pd.DataFrame, loan_id_col: str) -> pd.DataFrame:
    """
    Aggregate accruals and write-offs per loan ID.
    Accruals: je_itm contains "Accrual Amount"
    Write-offs: je_itm contains "Write-off Amount"

    Separates Normal accruals from Reversal accruals for transparency.
    """
    # Identify Normal accruals (new accruals - should be positive/DR)
    normal_accruals = synthetic_prepared[
        (synthetic_prepared['je_itm'].str.contains('Accrual Amount', case=False, na=False)) &
        (synthetic_prepared['jrnl_drcn_type'] == 'Normal')
    ].groupby(loan_id_col)['Accounting transaction Amount-114200'].sum().reset_index()
    normal_accruals.columns = [loan_id_col, 'Normal Accruals']

    # Identify Reversal accruals (reversing prior accruals - should be negative/CR)
    reversal_accruals = synthetic_prepared[
        (synthetic_prepared['je_itm'].str.contains('Accrual Amount', case=False, na=False)) &
        (synthetic_prepared['jrnl_drcn_type'] == 'Reversal')
    ].groupby(loan_id_col)['Accounting transaction Amount-114200'].sum().reset_index()
    reversal_accruals.columns = [loan_id_col, 'Reversal Accruals']

    # Net accruals
    all_accruals = synthetic_prepared[
        synthetic_prepared['je_itm'].str.contains('Accrual Amount', case=False, na=False)
    ].groupby(loan_id_col)['Accounting transaction Amount-114200'].sum().reset_index()
    all_accruals.columns = [loan_id_col, 'Accruals']

    # Write-offs
    writeoffs = synthetic_prepared[
        synthetic_prepared['je_itm'].str.contains('Write-off Amount', case=False, na=False)
    ].groupby(loan_id_col)['Accounting transaction Amount-114200'].sum().reset_index()
    writeoffs.columns = [loan_id_col, 'Write-offs']

    # Merge all components
    result = all_accruals.merge(normal_accruals, on=loan_id_col, how='outer')
    result = result.merge(reversal_accruals, on=loan_id_col, how='outer')
    result = result.merge(writeoffs, on=loan_id_col, how='outer').fillna(0)

    return result

def build_rollforward(
    prior_month_df: pd.DataFrame,
    current_transactions: pd.DataFrame,
    credit_ops_df: pd.DataFrame,
    synthetic_df: pd.DataFrame,
    loan_id_col: str
) -> pd.DataFrame:
    """
    Build current month rollforward:
    GL Balance = Prior Adj GL + Reversed Prior Write-offs + Accruals + Write-offs
    Write-off NR = GL - Credit Ops (only for NON-ASP loans, always negative)
    Adjusted GL = GL + Write-off NR
    Diff = Adjusted GL - Credit Ops
    """
    # Start with prior month data - detect column name
    prior_adj_col = None
    for col in prior_month_df.columns:
        if 'adjusted' in col.lower() and 'gl' in col.lower():
            prior_adj_col = col
            break

    if not prior_adj_col:
        prior_adj_col = 'Adjusted GL July'  # Default from data inspection

    rollforward = prior_month_df[[loan_id_col, prior_adj_col]].copy()
    rollforward.columns = [loan_id_col, 'Prior Adj GL']

    # Add reversed prior write-offs if available
    writeoff_col = None
    for col in prior_month_df.columns:
        if 'write-off' in col.lower() and 'nr' in col.lower():
            writeoff_col = col
            break

    if writeoff_col:
        reversed_writeoffs = prior_month_df[[loan_id_col, writeoff_col]].copy()
        reversed_writeoffs['Reversed Prior Write-offs'] = -reversed_writeoffs[writeoff_col]
        rollforward = rollforward.merge(
            reversed_writeoffs[[loan_id_col, 'Reversed Prior Write-offs']],
            on=loan_id_col,
            how='outer'
        )
    else:
        rollforward['Reversed Prior Write-offs'] = 0

    # Add current month accruals and write-offs
    rollforward = rollforward.merge(current_transactions, on=loan_id_col, how='outer')

    # Add Credit Ops estimates - use Final Estimated Recoverable
    credit_ops_clean = credit_ops_df[[loan_id_col, 'Final Estimated Recoverable']].copy()
    credit_ops_clean.columns = [loan_id_col, 'Credit Ops']
    rollforward = rollforward.merge(credit_ops_clean, on=loan_id_col, how='outer')

    # Add ASP tagging from synthetic loans data
    asp_mapping = synthetic_df[[loan_id_col, 'ln_exp']].drop_duplicates()
    asp_mapping['is_ASP'] = asp_mapping['ln_exp'] == 'ASP'
    rollforward = rollforward.merge(
        asp_mapping[[loan_id_col, 'is_ASP']],
        on=loan_id_col,
        how='left'
    )
    rollforward['is_ASP'] = rollforward['is_ASP'].fillna(False)

    # Fill NaN values with 0
    rollforward = rollforward.fillna(0)

    # Calculate GL Balance
    rollforward['GL Balance'] = (
        rollforward['Prior Adj GL'] +
        rollforward['Reversed Prior Write-offs'] +
        rollforward['Accruals'] +
        rollforward['Write-offs']
    )

    # Calculate Write-off NR (only for non-ASP loans, always negative)
    rollforward['Write-off NR'] = np.where(
        rollforward['is_ASP'],
        0,
        np.minimum(rollforward['GL Balance'] - rollforward['Credit Ops'], 0)
    )

    # Calculate Adjusted GL
    rollforward['Adjusted GL'] = rollforward['GL Balance'] + rollforward['Write-off NR']

    # Calculate Diff
    rollforward['Diff'] = rollforward['Adjusted GL'] - rollforward['Credit Ops']

    return rollforward

def apply_validations(
    rollforward_df: pd.DataFrame,
    row_tolerance_dollars: float,
    row_tolerance_percent: float,
    aggregate_tolerance: float
) -> Tuple[pd.DataFrame, Dict]:
    """
    Apply validation rules:
    1. Flag rows where Diff > tolerance
    2. Check aggregate tie-out
    """
    # Row-level validation
    rollforward_df['Flag_Dollar'] = abs(rollforward_df['Diff']) > row_tolerance_dollars
    rollforward_df['Flag_Percent'] = (
        abs(rollforward_df['Diff'] / rollforward_df['Credit Ops'].replace(0, np.nan)) > (row_tolerance_percent / 100)
    )
    rollforward_df['Flag'] = rollforward_df['Flag_Dollar'] | rollforward_df['Flag_Percent']

    # Aggregate validation
    total_adj_gl = rollforward_df['Adjusted GL'].sum()
    total_credit_ops = rollforward_df['Credit Ops'].sum()
    aggregate_diff = total_adj_gl - total_credit_ops
    aggregate_pass = abs(aggregate_diff) <= aggregate_tolerance

    validation_summary = {
        'Total Adjusted GL': total_adj_gl,
        'Total Credit Ops': total_credit_ops,
        'Aggregate Diff': aggregate_diff,
        'Aggregate Tolerance': aggregate_tolerance,
        'Aggregate Pass': aggregate_pass,
        'Flagged Loans': rollforward_df['Flag'].sum()
    }

    return rollforward_df, validation_summary

def generate_mje_summary(rollforward_df: pd.DataFrame) -> pd.DataFrame:
    """
    Generate MJE summary:
    Debit 612810 / Credit 114200
    """
    total_writeoff_nr = rollforward_df['Write-off NR'].sum()

    mje_summary = pd.DataFrame({
        'Account': ['612810 - Write-off Expense', '114200 - Allowance for Loan Losses'],
        'Debit': [abs(total_writeoff_nr), 0],
        'Credit': [0, abs(total_writeoff_nr)],
        'Description': [
            'Write-off non-recoverable portion',
            'Adjust allowance account'
        ]
    })

    return mje_summary

def create_excel_output(
    rollforward_df: pd.DataFrame,
    mje_summary: pd.DataFrame,
    validation_summary: Dict,
    recon_summary: pd.DataFrame,
    audit_trail: pd.DataFrame,
    transaction_detail: pd.DataFrame
) -> BytesIO:
    """Create Excel workbook with multiple sheets including audit trails."""
    output = BytesIO()

    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        # Sheet 1: Reconciliation Summary (high-level overview)
        recon_summary.to_excel(writer, sheet_name='Recon Summary', index=False)

        # Sheet 2: Rollforward workpaper (main calculation)
        rollforward_df.to_excel(writer, sheet_name='Rollforward', index=False)

        # Sheet 3: MJE Summary (journal entry)
        mje_summary.to_excel(writer, sheet_name='MJE Summary', index=False)

        # Sheet 4: Validation Results (tolerance checks)
        validation_df = pd.DataFrame([validation_summary]).T
        validation_df.columns = ['Value']
        validation_df.to_excel(writer, sheet_name='Validation Results')

        # Sheet 5: Flagged Loans (exceptions)
        flagged = rollforward_df[rollforward_df['Flag'] == True]
        flagged.to_excel(writer, sheet_name='Flagged Loans', index=False)

        # Sheet 6: Audit Trail (data lineage per loan)
        audit_trail.to_excel(writer, sheet_name='Audit Trail', index=False)

        # Sheet 7: Transaction Detail (all source transactions)
        transaction_detail.to_excel(writer, sheet_name='Transaction Detail', index=False)

        # Sheet 8: ASP vs NON-ASP Breakdown
        asp_summary = rollforward_df.groupby('is_ASP').agg({
            'loan_id': 'count',
            'Prior Adj GL': 'sum',
            'Accruals': 'sum',
            'Write-offs': 'sum',
            'GL Balance': 'sum',
            'Write-off NR': 'sum',
            'Adjusted GL': 'sum',
            'Credit Ops': 'sum',
            'Diff': 'sum'
        }).reset_index()
        asp_summary['is_ASP'] = asp_summary['is_ASP'].map({True: 'ASP', False: 'NON-ASP'})
        asp_summary.rename(columns={'loan_id': 'Loan Count', 'is_ASP': 'Loan Type'}, inplace=True)
        asp_summary.to_excel(writer, sheet_name='ASP Breakdown', index=False)

    output.seek(0)
    return output

# ============================================================================
# STREAMLIT UI
# ============================================================================

# Define data folder and file paths
DATA_FOLDER = "FNMA Synthetic Data"
FILE_PATHS = {
    'synthetic': f"{DATA_FOLDER}/calculate_servicer_receivable.xlsx",
    'credit_ops': f"{DATA_FOLDER}/credit_ops_p360_aligned_ids_fixed.xlsx",
    'posting_rules': f"{DATA_FOLDER}/postingrule_exact.xlsx",
    'prior_month': f"{DATA_FOLDER}/july_rollforward_workpaper_aligned (1).xlsx"
}

# Display file paths being used
st.sidebar.header("Data Source Files")
st.sidebar.info(f"""
**Auto-loading from:** `{DATA_FOLDER}/`

1. Calculate Servicer Receivable
2. Credit Ops
3. Posting Rules
4. Prior Month Workpaper
""")

st.sidebar.header("Configure Tolerances")

# Tolerance inputs
row_tolerance_dollars = st.sidebar.number_input(
    "Row-level Diff Tolerance ($)",
    min_value=0.0,
    value=100.0,
    step=10.0
)

row_tolerance_percent = st.sidebar.number_input(
    "Row-level Diff Tolerance (%)",
    min_value=0.0,
    value=5.0,
    step=0.5
)

aggregate_tolerance = st.sidebar.number_input(
    "Aggregate Tie-out Tolerance ($)",
    min_value=0.0,
    value=1000.0,
    step=100.0
)

st.sidebar.header("Execute")
run_analysis = st.sidebar.button("Run Analysis", type="primary")

# ============================================================================
# MAIN PROCESSING
# ============================================================================

if run_analysis:
    # Check all files exist
    import os
    missing_files = [name for name, path in FILE_PATHS.items() if not os.path.exists(path)]

    if missing_files:
        st.error(f"ERROR: Missing required files: {', '.join(missing_files)}")
        st.error(f"Please ensure all files are present in the '{DATA_FOLDER}' folder.")
    else:
        try:
            with st.spinner("Loading data files..."):
                # Load files from folder
                synthetic_df = pd.read_excel(FILE_PATHS['synthetic'])
                credit_ops_df = pd.read_excel(FILE_PATHS['credit_ops'])
                posting_rules_df = pd.read_excel(FILE_PATHS['posting_rules'])
                prior_month_df = pd.read_excel(FILE_PATHS['prior_month'])

                st.success("SUCCESS: Files loaded successfully")

                # Validation step
                st.subheader("Data Validation")

                # Define expected columns based on actual data structure
                synthetic_required = ['bus_ev', 'actg_ev', 'je_itm',
                                     'jrnl_drcn_type', 'jrnl_tran_amt', 'fins_id', 'ln_exp']
                posting_rules_required = ['key', 'DR/CR']
                credit_ops_required = ['Fnm Ln Id', 'Final Estimated Recoverable']

                validation_errors = []

                # Validate Calculate Servicer Receivable file
                valid, missing = validate_required_columns(synthetic_df, synthetic_required, "Calculate Servicer Receivable")
                if not valid:
                    validation_errors.append(f"Calculate Servicer Receivable missing columns: {missing}")

                # Validate posting rules
                valid, missing = validate_required_columns(posting_rules_df, posting_rules_required, "Posting Rules")
                if not valid:
                    validation_errors.append(f"Posting Rules missing columns: {missing}")

                # Validate credit ops
                valid, missing = validate_required_columns(credit_ops_df, credit_ops_required, "Credit Ops")
                if not valid:
                    validation_errors.append(f"Credit Ops missing columns: {missing}")

                if validation_errors:
                    for error in validation_errors:
                        st.error(f" {error}")
                    st.stop()

                st.success(" All required columns present")

                # Standardize loan ID column name across ALL dataframes
                # Use 'loan_id' as the universal column name
                loan_id_col = 'loan_id'

                # Map various loan ID column names to standardized name
                loan_id_mappings = {
                    'fins_id': loan_id_col,
                    'Fnm Ln Id': loan_id_col,
                    'fnm ln id': loan_id_col,
                    'loan_nbr': loan_id_col,
                    'loan_number': loan_id_col,
                    'loanid': loan_id_col
                }

                # Rename in each dataframe
                for df, df_name in [(synthetic_df, 'Synthetic'), (credit_ops_df, 'Credit Ops'), (prior_month_df, 'Prior Month')]:
                    for col in df.columns:
                        if col in loan_id_mappings:
                            df.rename(columns={col: loan_id_mappings[col]}, inplace=True)
                            st.info(f" {df_name}: Renamed '{col}' → '{loan_id_col}'")
                            break

                # Verify all dataframes have the standardized loan_id column
                if loan_id_col not in synthetic_df.columns:
                    st.error(f"ERROR: Could not find loan ID column in Calculate Servicer Receivable. Available: {list(synthetic_df.columns)}")
                    st.stop()
                if loan_id_col not in credit_ops_df.columns:
                    st.error(f"ERROR: Could not find loan ID column in Credit Ops. Available: {list(credit_ops_df.columns)}")
                    st.stop()
                if loan_id_col not in prior_month_df.columns:
                    st.error(f"ERROR: Could not find loan ID column in Prior Month. Available: {list(prior_month_df.columns)}")
                    st.stop()

                st.success(f"SUCCESS: All dataframes standardized to use '{loan_id_col}' column")

                # Processing steps
                st.subheader("Processing")

                with st.spinner("Preparing servicer receivable data..."):
                    synthetic_prepared = prepare_synthetic_loans(synthetic_df, posting_rules_df)
                    st.success(f"SUCCESS: Prepared {len(synthetic_prepared)} transactions")

                with st.spinner("Aggregating accruals and write-offs..."):
                    current_transactions = aggregate_accruals_writeoffs(synthetic_prepared, loan_id_col)
                    st.success(f"SUCCESS: Aggregated data for {len(current_transactions)} loans")

                with st.spinner("Building rollforward..."):
                    rollforward_df = build_rollforward(
                        prior_month_df,
                        current_transactions,
                        credit_ops_df,
                        synthetic_df,
                        loan_id_col
                    )
                    st.success(f"SUCCESS: Built rollforward for {len(rollforward_df)} loans")

                with st.spinner("Applying validation rules..."):
                    rollforward_df, validation_summary = apply_validations(
                        rollforward_df,
                        row_tolerance_dollars,
                        row_tolerance_percent,
                        aggregate_tolerance
                    )
                    st.success("SUCCESS: Validation complete")

                with st.spinner("Generating MJE summary..."):
                    mje_summary = generate_mje_summary(rollforward_df)
                    st.success("SUCCESS: MJE summary generated")

                with st.spinner("Generating audit reports..."):
                    recon_summary = create_reconciliation_summary(rollforward_df, validation_summary, loan_id_col)
                    audit_trail = create_audit_trail(synthetic_df, synthetic_prepared, current_transactions, rollforward_df, loan_id_col)
                    transaction_detail = create_transaction_detail(synthetic_prepared, loan_id_col)
                    st.success("SUCCESS: Audit reports generated")

                # Display results
                st.subheader("Results")

                col1, col2, col3 = st.columns(3)
                with col1:
                    st.metric("Total Adjusted GL", f"${validation_summary['Total Adjusted GL']:,.2f}")
                with col2:
                    st.metric("Total Credit Ops", f"${validation_summary['Total Credit Ops']:,.2f}")
                with col3:
                    st.metric("Aggregate Diff", f"${validation_summary['Aggregate Diff']:,.2f}")

                if validation_summary['Aggregate Pass']:
                    st.success(f"SUCCESS: Aggregate tie-out PASSED (within ${aggregate_tolerance:,.2f})")
                else:
                    st.error(f"ERROR: Aggregate tie-out FAILED (exceeds ${aggregate_tolerance:,.2f})")

                st.warning(f"WARNING: {validation_summary['Flagged Loans']} loans flagged for review")

                # Show Reconciliation Summary
                st.subheader("Reconciliation Summary")
                st.dataframe(recon_summary, use_container_width=True)

                # Show MJE Summary
                st.subheader("MJE Summary")
                st.dataframe(mje_summary, use_container_width=True)

                # Show top flagged loans
                if validation_summary['Flagged Loans'] > 0:
                    st.subheader("Top 10 Flagged Loans")
                    flagged = rollforward_df[rollforward_df['Flag'] == True].nlargest(10, 'Diff', keep='all')
                    st.dataframe(flagged[[loan_id_col, 'GL Balance', 'Credit Ops', 'Adjusted GL', 'Diff']],
                               use_container_width=True)

                # Show sample audit trail
                st.subheader("Sample Audit Trail (First 10 Loans)")
                st.dataframe(audit_trail.head(10), use_container_width=True)

                # Generate Excel output
                with st.spinner("Generating Excel workbook..."):
                    excel_output = create_excel_output(
                        rollforward_df,
                        mje_summary,
                        validation_summary,
                        recon_summary,
                        audit_trail,
                        transaction_detail
                    )

                # Download button
                st.download_button(
                    label="Download Complete Workbook (8 Sheets)",
                    data=excel_output,
                    file_name="MJE_Reconciliation_Output.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    type="primary"
                )

                st.info("""
                **Excel Output Contains:**
                1. Recon Summary - High-level statistics
                2. Rollforward - Loan-level calculations
                3. MJE Summary - Journal entry details
                4. Validation Results - Tolerance checks
                5. Flagged Loans - Exceptions requiring review
                6. Audit Trail - Data lineage per loan
                7. Transaction Detail - All source transactions
                8. ASP Breakdown - ASP vs NON-ASP summary
                """)

        except Exception as e:
            st.error(f"ERROR: Error during processing: {str(e)}")
            st.exception(e)

else:
    st.info("Configure tolerances, then click **Run Analysis**")

    # Show instructions
    with st.expander("Instructions"):
        st.markdown("""
        ### How to Use This Tool

        1. **Data Files** (auto-loaded from FNMA Synthetic Data folder):
           - Calculate Servicer Receivable: Transaction-level data (includes ASP tagging in ln_exp column)
           - Credit Ops: Estimated loan loss amounts
           - Posting Rules: GL account mapping rules with DR/CR flags
           - Prior Month Workpaper: Previous month's adjusted GL balances

        2. **Configure Tolerances** (sidebar):
           - Row-level tolerance: Flags individual loans with differences exceeding threshold
           - Aggregate tolerance: Validates total GL vs total Credit Ops estimate

        3. **Run Analysis**: Click the button to process data

        4. **Review Results**:
           - Validation summary
           - MJE entries (DR 612810 / CR 114200)
           - Flagged loans for review

        5. **Download**: Export complete workbook with all calculations

        ### Key Calculations
        - **GL Balance** = Prior Adj GL + Reversed Prior Write-offs + Accruals + Write-offs
        - **Write-off NR** = GL - Credit Ops (non-ASP loans only, always negative)
        - **Adjusted GL** = GL + Write-off NR
        - **Diff** = Adjusted GL - Credit Ops
        """)