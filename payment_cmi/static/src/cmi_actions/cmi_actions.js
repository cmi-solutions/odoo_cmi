/** @odoo-module **/

import { Component, proxy, signal, t, useProps } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatFloat } from "@web/core/utils/numbers";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const STATE_CLASSES = {
    initiated: "text-bg-info",
    pre_confirmation_required: "text-bg-warning",
    confirmed: "text-bg-success",
    partially_refunded: "text-bg-warning",
    refunded: "text-bg-secondary",
    voided: "text-bg-secondary",
    client_cancelled: "text-bg-light",
    failed: "text-bg-danger",
    capture_failed: "text-bg-danger",
};

export function formatAmount(value) {
    return formatFloat(value || 0, { digits: [16, 2] });
}

/** An amount typed by the user: their decimal separator, or "." / "," for decimals. */
function parseAmount(value) {
    let text = String(value || "").replace(/\s/g, "");
    const { thousandsSep, decimalPoint } = localization;
    if (thousandsSep && thousandsSep !== decimalPoint && text.includes(decimalPoint)) {
        text = text.split(thousandsSep).join("");
    }
    text = text.replace(decimalPoint, ".").replace(",", ".");
    if (!/^\d+(\.\d+)?$/.test(text)) {
        return NaN;
    }
    return Math.round(parseFloat(text) * 100) / 100;
}

/** Refund through the CMI API: in MAD, the currency CMI charged. */
export class CmiRefundDialog extends Component {
    static template = "payment_cmi.CmiRefundDialog";
    static components = { Dialog };
    // Owl 3 (Odoo 20): props declared with useProps; t-model binds signals.
    props = useProps({ close: t.function(), panel: t.object(), onConfirm: t.function() });
    mode = signal("full");
    amount = signal("");
    reason = signal("");

    setup() {
        this.formatAmount = formatAmount;
        this.title = _t("CMI API Refund");
        this.state = proxy({ error: "", busy: false });
    }

    get balance() {
        return this.props.panel.balance;
    }

    get amountMad() {
        return this.mode() === "full" ? this.balance.remaining : parseAmount(this.amount());
    }

    get fullLabel() {
        return _t("Refund the remaining balance (%s MAD)", formatAmount(this.balance.remaining));
    }

    get oidLabel() {
        return _t("Order ID %s", this.props.panel.oid);
    }

    get orderEquivalent() {
        const amount = this.amountMad;
        if (!this.props.panel.converted || !(amount > 0) || !(this.balance.rate > 0)) {
            return "";
        }
        return `≈ ${formatAmount(amount / this.balance.rate)} ${this.props.panel.currency}`;
    }

    async confirm() {
        const amount = this.amountMad;
        if (!(amount > 0)) {
            this.state.error = _t("Enter a valid amount.");
            return;
        }
        if (amount > this.balance.remaining + 0.001) {
            this.state.error = _t("The amount exceeds the refundable balance (%s MAD).", formatAmount(this.balance.remaining));
            return;
        }
        this.state.error = "";
        this.state.busy = true;
        try {
            await this.props.onConfirm(this.mode() === "full" ? null : amount, this.reason().trim());
        } finally {
            this.props.close();
        }
    }
}

/** CMI Status of a payment: its CMI state, the MAD equivalent and what was refunded. */
export class CmiStatusField extends Component {
    static template = "payment_cmi.CmiStatusField";
    props = useProps(standardFieldProps);

    setup() {
        this.formatAmount = formatAmount;
    }

    get value() {
        return this.props.record.data[this.props.name] || "";
    }

    get label() {
        const selection = this.props.record.fields[this.props.name].selection || [];
        const option = selection.find(([value]) => value === this.value);
        return option ? option[1] : "";
    }

    /** The payment details, when the view also loads them (cmi_panel). */
    get panel() {
        const data = this.props.record.data;
        return ("cmi_panel" in data && data.cmi_panel) || null;
    }

    get stateClass() {
        return STATE_CLASSES[this.value] || "text-bg-light";
    }

    get title() {
        const panel = this.panel;
        if (!panel) {
            return "";
        }
        return panel.trans_stat_label ? _t("CMI: %s", panel.trans_stat_label) : panel.oid || "";
    }

    get refundedTotal() {
        const balance = this.panel && this.panel.balance;
        return balance && balance.refunded > 0.001 ? balance.refunded : 0;
    }

    get refundedLabel() {
        return _t("Refunded: %s MAD", formatAmount(this.refundedTotal));
    }

    get converted() {
        const panel = this.panel;
        return Boolean(panel && panel.converted && panel.balance);
    }
}

export const cmiStatusField = {
    component: CmiStatusField,
    displayName: _t("CMI Status"),
    supportedTypes: ["selection"],
};

registry.category("fields").add("cmi_status", cmiStatusField);

/** CMI Actions of a payment: Confirm, Void, Refund and Check CMI (Complete Kit). */
export class CmiActionsField extends Component {
    static template = "payment_cmi.CmiActionsField";
    props = useProps(standardFieldProps);

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.formatAmount = formatAmount;
        this.state = proxy({ busy: false });
    }

    get panel() {
        return this.props.record.data[this.props.name] || null;
    }

    get refundedTotal() {
        const balance = this.panel.balance;
        return balance && balance.refunded > 0.001 ? balance.refunded : 0;
    }

    get refundLabel() {
        return this.refundedTotal
            ? _t("Refund (%s MAD)", formatAmount(this.panel.balance.remaining))
            : _t("Refund");
    }

    has(action) {
        return Boolean(this.panel && this.panel.actions.includes(action));
    }

    async callCmi(action, kwargs = {}) {
        const record = this.props.record;
        return this.orm.call(record.resModel, "cmi_action", [[record.resId], action], kwargs);
    }

    async run(action, kwargs = {}) {
        if (this.state.busy) {
            return;
        }
        const record = this.props.record;
        if ((await record.isDirty()) && !(await record.save())) {
            return;
        }
        this.state.busy = true;
        try {
            const result = await this.callCmi(action, kwargs);
            this.notification.add(result.message, {
                title: _t("CMI"),
                type: result.type || (result.ok ? "success" : "danger"),
                sticky: !result.ok,
            });
        } finally {
            this.state.busy = false;
        }
        await record.model.load();
    }

    async onConfirm() {
        if (this.state.busy) {
            return;
        }
        // Advisory: an old pre-authorization may surprise the customer when it is charged.
        this.state.busy = true;
        let days = 0;
        try {
            days = (await this.callCmi("preauth_age")).days || 0;
        } catch {
            days = 0;
        } finally {
            this.state.busy = false;
        }
        if (days > 0) {
            this.dialog.add(ConfirmationDialog, {
                title: _t("Confirm this payment? Order ID %s", this.panel.oid),
                body: _t(
                    "This payment was pre-authorized %s days ago. We recommend informing the customer before you confirm. A charge they no longer expect can lead to a chargeback later.",
                    days
                ),
                confirmLabel: _t("Confirm anyway"),
                confirmClass: "btn-success",
                cancelLabel: _t("Go back"),
                confirm: () => this.run("confirm"),
                cancel: () => {},
            });
            return;
        }
        await this.run("confirm");
    }

    onVoid() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("CMI cancellation (Void): Order ID %s", this.panel.oid),
            body: _t(
                "Warning: this action cannot be undone. The CMI payment authorization will be permanently cancelled with the customer's bank, the funds held on the card are released immediately, and this payment can never be confirmed or charged later. Unless it is already delivered or invoiced, the sales order is cancelled too."
            ),
            confirmLabel: _t("Confirm cancellation (cannot be undone)"),
            confirmClass: "btn-danger",
            cancelLabel: _t("Keep the order"),
            confirm: () => this.run("void"),
            cancel: () => {},
        });
    }

    onRefund() {
        this.dialog.add(CmiRefundDialog, {
            panel: this.panel,
            onConfirm: (amount, reason) => this.run("refund", { amount, reason }),
        });
    }

    onCheck() {
        return this.run("check");
    }
}

export const cmiActionsField = {
    component: CmiActionsField,
    displayName: _t("CMI Actions"),
    supportedTypes: ["json"],
};

registry.category("fields").add("cmi_actions", cmiActionsField);
