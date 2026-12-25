// Écarts Aramex sur le brouillon d'Encaissement Paiement.
//
// Le brouillon est créé par bank_retenue_sync même quand l'advice Aramex ne colle pas
// parfaitement aux pièces (delta de paiement, ligne sans PE) : ces écarts sont enregistrés en
// « BRS Ecart Encaissement » et BLOQUENT la soumission (hook before_submit). Ce fichier ajoute
// les boutons de résolution — l'intervention humaine voulue. Les gestes serveur reprennent les
// mécanismes maison de customization_app (dette « Dette non payée », avoir flottant + ligne
// d'échéancier « Avoir client », perte liée à la commande) — cf. encaissement/ecarts.py.
//
// Règles d'affichage (décisions utilisateur 2026-08-18) :
//   Delta paiement : Perte / Ajustement toujours ; Avoir SEULEMENT si le client a encore un
//                    avoir flottant suffisant (`avoir_disponible` >= delta).
//   Sans pièce     : Ajustement (reclasser une PE) ; Ignorer si montant <= 1 DT.
//                    Chèque d'un bordereau : « Pas un client » (remboursement d'assurance,
//                    25/12/2026) — écriture banque / compte choisi, sans faux client.
//   Bordereau en double : aucun bouton, la note nomme les paiements (décision 02/10/2026) —
//                    supprimer la commande en double puis « Recalculer les écarts ».
// Chaque action ouvre un champ « Note » libre, posé dans les références des pièces créées.

frappe.ui.form.on("Encaissement Paiement", {
	refresh(frm) {
		if (frm.is_new()) return;
		frappe.call({
			method: "bank_retenue_sync.encaissement.ecarts.liste",
			args: { encaissement: frm.doc.name },
			callback(r) {
				const ecarts = r.message || [];
				if (!ecarts.length) return;
				const bloquants = ecarts.filter(
					(e) => e.bloquant && e.statut === "À traiter"
				);
				const btn = frm.add_custom_button(
					__("Écarts Aramex ({0})", [ecarts.length]),
					() => brs_show_ecarts(frm, ecarts)
				);
				if (btn && bloquants.length) {
					btn.removeClass("btn-default").addClass("btn-danger");
				}
				if (bloquants.length && frm.doc.docstatus === 0) {
					// Le bandeau est CLIQUABLE : c'est l'entree principale — le bouton de la
					// barre d'outils peut etre replie dans « ⋯ » selon la largeur d'ecran.
					frm.dashboard.set_headline(
						__("{0} écart(s) Aramex bloquent la soumission — ", [bloquants.length]) +
							'<a class="brs-voir-ecarts" style="text-decoration:underline;cursor:pointer;font-weight:bold">' +
							__("voir / résoudre les écarts") +
							"</a>"
					);
					frm.$wrapper
						.find(".brs-voir-ecarts")
						.on("click", () => brs_show_ecarts(frm, ecarts));
				}
			},
		});
	},
});

function brs_show_ecarts(frm, ecarts) {
	const fmt = (v) => format_currency(v, "TND", 3);
	const rows = ecarts
		.map((e) => {
			const badge =
				e.statut === "À traiter" && e.bloquant
					? '<span class="indicator-pill red">' + __("Bloquant") + "</span>"
					: '<span class="indicator-pill ' +
					  (e.statut === "Résolu" ? "green" : "gray") +
					  '">' +
					  __(e.statut) +
					  "</span>";
			let actions;
			if (e.statut === "À traiter" && e.bloquant) {
				const b = [];
				if (e.type_ecart === "Delta paiement" && e.ecart < 0) {
					// Advice > pièce : Aramex verse PLUS que le paiement enregistré.
					// La PE a été saisie trop bas — une seule issue, la porter au
					// montant de l'advice (décision 28/08/2026).
					b.push(
						`<button class="btn btn-xs btn-primary brs-act" data-action="regularisation" data-ecart="${e.name}"
							title="${__("Le client a bien payé le montant de l'advice")}">${__("Régulariser")}</button>`
					);
				} else if (e.type_ecart === "Delta paiement") {
					b.push(
						`<button class="btn btn-xs btn-danger brs-act" data-action="perte" data-ecart="${e.name}">${__("Perte")}</button>`,
						`<button class="btn btn-xs btn-warning brs-act" data-action="ajust-delta" data-ecart="${e.name}">${__("Ajustement")}</button>`
					);
					if (e.avoir_disponible >= e.ecart) {
						b.push(
							`<button class="btn btn-xs btn-info brs-act" data-action="avoir" data-ecart="${e.name}" title="${__(
								"Avoir flottant disponible : {0}",
								[fmt(e.avoir_disponible)]
							)}">${__("Avoir")}</button>`
						);
					}
				} else if (e.type_ecart === "Sans pièce") {
					b.push(
						`<button class="btn btn-xs btn-warning brs-act" data-action="ajust-piece" data-ecart="${e.name}">${__("Ajustement")}</button>`
					);
					if (e.hors_client) {
						b.push(
							`<button class="btn btn-xs btn-default brs-act" data-action="hors-client" data-ecart="${e.name}"
								title="${__("Ce chèque ne vient pas d'un client : remboursement d'assurance, d'un fournisseur, d'un organisme")}">${__("Pas un client")}</button>`
						);
					}
					if (e.ignorable) {
						b.push(
							`<button class="btn btn-xs btn-secondary brs-act" data-action="ignorer" data-ecart="${e.name}">${__("Ignorer")}</button>`
						);
					}
				} else if (e.type_ecart === "Bordereau en double") {
					// Aucun bouton : la seule issue est de supprimer la commande en double et son
					// paiement, puis « Recalculer les écarts ». La note nomme les paiements.
					b.push(
						`<span style="color:var(--red-600);font-size:11px">${frappe.utils.escape_html(
							e.note || ""
						)}</span>`
					);
				}
				actions = b.join(" ");
			} else {
				actions = frappe.utils.escape_html(
					(e.resolution || "") +
						(e.piece_resolution ? " → " + e.piece_resolution : "")
				);
			}
			return `<tr>
				<td>${frappe.utils.escape_html(e.type_ecart)} <span style="color:var(--text-muted);font-size:10px">${frappe.utils.escape_html(
				e.flux || ""
			)}</span> ${badge}</td>
				<td>${frappe.utils.escape_html(e.suivi || "")}</td>
				<td>${frappe.utils.escape_html(e.client || "")}</td>
				<td class="text-right">${fmt(e.montant_advice)}</td>
				<td class="text-right">${fmt(e.montant_piece)}</td>
				<td class="text-right">${fmt(e.ecart)}</td>
				<td>${actions}</td>
			</tr>`;
		})
		.join("");
	const d = new frappe.ui.Dialog({
		title: __("Écarts Aramex — {0}", [frm.doc.name]),
		size: "extra-large",
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "tbl",
				options: `<table class="table table-bordered" style="font-size:12px">
					<thead><tr>
						<th>${__("Type")}</th><th>${__("Suivi")}</th><th>${__("Client")}</th>
						<th class="text-right">${__("Advice")}</th>
						<th class="text-right">${__("Pièce")}</th>
						<th class="text-right">${__("Écart")}</th><th>${__("Résolution")}</th>
					</tr></thead><tbody>${rows}</tbody></table>`,
			},
		],
		// Les écarts sont des constats FIGÉS au rapprochement : une Payment Entry
		// corrigée à la main ensuite ne les change pas. Ce bouton confronte les
		// écarts encore à traiter à l'état actuel de la base.
		primary_action_label: __("Recalculer les écarts"),
		primary_action() {
			frappe.call({
				method: "bank_retenue_sync.encaissement.ecarts.recalculer",
				args: { encaissement: frm.doc.name },
				freeze: true,
				freeze_message: __("Confrontation aux paiements actuels…"),
				callback: (r) => {
					const m = r.message || {};
					d.hide();
					frappe.msgprint({
						title: __("Recalcul terminé"),
						indicator: (m.orphelins || []).length ? "orange" : "green",
						message:
							__("{0} écart(s) fermé(s), {1} mis à jour, {2} inchangé(s).", [
								(m.fermes || []).length,
								(m.maj || []).length,
								m.inchanges || 0,
							]) +
							((m.orphelins || []).length
								? "<br>" +
								  __("⚠️ Pièce introuvable pour : {0}", [
										frappe.utils.escape_html((m.orphelins || []).join(", ")),
								  ])
								: ""),
					});
					frm.reload_doc();
				},
			});
		},
	});
	d.show();
	const done = () => {
		d.hide();
		frm.reload_doc();
	};
	const NOTE_FIELD = {
		fieldtype: "Small Text",
		fieldname: "note",
		label: __("Note (traçabilité — posée dans la référence des pièces créées)"),
	};
	const ACTIONS = {
		perte: {
			titre: __("Perte de non paiement"),
			fields: [NOTE_FIELD],
			args: (e, v) => ({ ecart: e, note: v.note }),
			method: "resoudre_perte",
			description: __(
				"La PE sera remplacée au montant réellement versé ; la différence part en Perte de non paiement, liée à la commande."
			),
		},
		"ajust-delta": {
			titre: __("Ajustement — le delta redevient une dette"),
			fields: [NOTE_FIELD],
			args: (e, v) => ({ ecart: e, note: v.note }),
			method: "resoudre_ajustement",
			description: __(
				"La PE sera remplacée au montant réellement versé ; le delta est recréé en dette (« Dette non payée », compte Dettes) liée à la commande."
			),
		},
		"ajust-piece": {
			titre: __("Ajustement — reclasser une PE existante"),
			fields: [
				{
					fieldtype: "Link",
					options: "Payment Entry",
					fieldname: "pe_source",
					reqd: 1,
					label: __("Payment Entry à reclasser (erreur de saisie)"),
					get_query: () => ({ filters: { docstatus: 1, payment_type: "Receive" } }),
				},
				NOTE_FIELD,
			],
			args: (e, v) => ({ ecart: e, pe_source: v.pe_source, note: v.note }),
			method: "resoudre_ajustement",
			description: __(
				"La PE choisie sera reclassée sur Livraison Aramex avec le n° de suivi de l'advice."
			),
		},
		avoir: {
			titre: __("Paiement par avoir"),
			fields: [NOTE_FIELD],
			args: (e, v) => ({ ecart: e, note: v.note }),
			method: "resoudre_avoir",
			description: __(
				"La PE sera remplacée au montant réellement versé ; une ligne d'échéancier « Avoir client » du delta est ajoutée à la commande (l'avoir flottant existant s'y applique)."
			),
		},
		regularisation: {
			titre: __("Régularisation — la pièce était trop basse"),
			fields: [NOTE_FIELD],
			args: (e, v) => ({ ecart: e, note: v.note }),
			method: "resoudre_regularisation",
			description: __(
				"La PE sera portée au montant de l'advice (le client a bien payé ce montant). Le supplément est affecté aux pièces de la commande tant qu'elles peuvent l'absorber ; le reste demeure au crédit du client."
			),
		},
		ignorer: {
			titre: __("Ignorer cet écart"),
			fields: [NOTE_FIELD],
			args: (e, v) => ({ ecart: e, note: v.note }),
			method: "resoudre_ignorer",
			description: __(
				"Aucune pièce ne sera créée ; le montant sera constaté par l'écart de paiement mensuel."
			),
		},
	};
	d.$wrapper.find(".brs-act").on("click", function () {
		if (this.dataset.action === "hors-client") {
			brs_hors_client(this.dataset.ecart, done);
			return;
		}
		const action = ACTIONS[this.dataset.action];
		const ecart = this.dataset.ecart;
		const dd = new frappe.ui.Dialog({
			title: action.titre,
			fields: [
				{ fieldtype: "HTML", options: `<p>${action.description}</p>` },
				...action.fields,
			],
			primary_action_label: __("Confirmer"),
			primary_action(v) {
				dd.hide();
				frappe
					.call({
						method: "bank_retenue_sync.encaissement.ecarts." + action.method,
						args: action.args(ecart, v),
						freeze: true,
					})
					.then(done);
			},
		});
		dd.show();
	});
}


// « Pas un client » — le chèque d'un bordereau qui n'est pas le paiement d'un client
// (remboursement d'assurance, 25/12/2026). L'opérateur choisit le compte en face et dit ce que
// c'est ; le serveur passe l'écriture banque / compte à la date du crédit et lève le blocage.
async function brs_hors_client(ecart, done) {
	const esc = frappe.utils.escape_html;
	const fmt = (v) => format_currency(v, "TND", 3);
	const r = await frappe.call({
		method: "bank_retenue_sync.encaissement.ecarts.preparer_hors_client",
		args: { ecart },
		freeze: true,
	});
	const x = r.message || {};
	const dd = new frappe.ui.Dialog({
		title: __("Ce chèque ne vient pas d'un client"),
		fields: [
			{ fieldtype: "HTML", fieldname: "entete" },
			{
				fieldtype: "Link",
				fieldname: "compte",
				options: "Account",
				reqd: 1,
				label: __("Compte en face (crédité)"),
				get_query: () => ({
					filters: {
						is_group: 0,
						disabled: 0,
						account_type: ["!=", "Receivable"],
						name: ["!=", x.compte_banque],
					},
				}),
				onchange: () => maj(),
			},
			{
				fieldtype: "Link",
				fieldname: "party",
				options: "Supplier",
				label: __("Fournisseur"),
				hidden: 1,
			},
			{
				fieldtype: "Small Text",
				fieldname: "motif",
				reqd: 1,
				label: __("Ce que c'est"),
				description: __(
					"Ex. : remboursement de l'assurance, sinistre du véhicule …, dossier n° … Écrit dans la remarque de l'écriture."
				),
			},
			{ fieldtype: "HTML", fieldname: "apercu" },
		],
		primary_action_label: __("Créer et valider l'écriture"),
		async primary_action(v) {
			const res = await frappe.call({
				method: "bank_retenue_sync.encaissement.ecarts.resoudre_hors_client",
				args: { ecart, compte: v.compte, motif: v.motif || "", party: v.party || null },
				freeze: true,
				freeze_message: __("Écriture et reclassement…"),
			});
			const y = res.message || {};
			dd.hide();
			if (y.ecriture) {
				frappe.show_alert(
					{
						message: __("Écriture {0} créée et validée ({1} au crédit de {2}).", [
							`<a href="/app/journal-entry/${encodeURIComponent(y.ecriture)}" target="_blank">${esc(y.ecriture)}</a>`,
							fmt(y.montant),
							esc(y.compte),
						]),
						indicator: "green",
					},
					12
				);
			}
			done();
		},
	});
	const maj = async () => {
		const compte = dd.get_value("compte");
		let fournisseur = false;
		if (compte) {
			const a = await frappe.db.get_value("Account", compte, "account_type");
			fournisseur = (a.message || {}).account_type === "Payable";
		}
		dd.set_df_property("party", "hidden", fournisseur ? 0 : 1);
		dd.set_df_property("party", "reqd", fournisseur ? 1 : 0);
		if (!fournisseur) dd.set_value("party", "");
		dd.fields_dict.apercu.$wrapper.html(
			compte
				? `<table class="table table-bordered" style="font-size:12px;margin-top:4px"><tbody>
					<tr><td>${__("Débit")} — ${esc(x.compte_banque || "")}</td><td class="text-right">${fmt(x.montant)}</td></tr>
					<tr><td>${__("Crédit")} — ${esc(compte)}</td><td class="text-right">${fmt(x.montant)}</td></tr>
				</tbody></table>
				<div class="text-muted" style="font-size:12px">${__(
					"Datée du {0}, elle cite le bordereau {1} : l'identification bancaire l'ajoutera aux chèques des clients. Le brouillon se valide ensuite normalement.",
					[esc(frappe.datetime.str_to_user(x.date)), esc(x.bon || "")]
				)}</div>`
				: ""
		);
	};
	dd.fields_dict.entete.$wrapper.html(
		`<p><b>${__("Chèque n° {0}", [esc(x.cheque || "")])}</b> · ${esc(x.emetteur || "")} · <b>${fmt(x.montant)}</b>
			· ${__("bordereau {0}", [esc(x.bon || "")])}</p>
		<p class="text-muted" style="font-size:12px">${__(
			"La banque a crédité {0} pour ce bordereau ; {1} y sont déjà inscrits. Aucun paiement de client n'est créé : une écriture porte ce chèque sur le compte que vous choisissez.",
			[fmt(x.credit), fmt(x.deja)]
		)}<br>${__(
			"Si c'est le chèque d'un client saisi ailleurs, fermez et utilisez « Ajustement »."
		)}</p>`
	);
	dd.show();
}
