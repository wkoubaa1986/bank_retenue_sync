// Pastille « TVA retenue — entreprise publique » sur la facture de vente.
//
// Un organisme public (RNTA, 21/05/2026) retient 25 % de la TVA en plus du 1 %. Le certificat
// reçu le porte, une écriture de journal diminue la facture d’autant (tej/retenue_tva.py) : la
// pastille dit pourquoi la facture est soldée sans que le client ait tout payé.
frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.docstatus !== 1) return;
		const facture = frm.doc.name;
		frappe.call({
			method: "bank_retenue_sync.tej.retenue_tva.de_la_facture",
			args: { sales_invoice: facture },
		}).then((r) => {
			// Réponse arrivée après un changement de fiche : elle ne concerne plus ce qui est à l’écran.
			if (frm.doc.name !== facture) return;
			$(frm.wrapper).find(".brs-tva-retenue").remove();
			const certificats = r.message || [];
			if (!certificats.length) return;
			// Au-dessus des onglets : le tableau de bord de la fiche est rangé dans l’onglet
			// « Connexions », une pastille posée là ne se verrait pas à l’ouverture.
			const zone = $('<div class="brs-tva-retenue" style="padding: 10px var(--padding-md) 0;"></div>');
			certificats.forEach((c) => {
				const montant = format_number(c.retenue_tva, null, 3);
				const texte = c.ecriture
					? __("{0} : {1} DT", [c.libelle, montant])
					: __("{0} : {1} DT — écriture à passer", [c.libelle, montant]);
				$('<span class="indicator-pill no-indicator-dot"></span>')
					.addClass(c.ecriture ? "blue" : "orange")
					.css({ cursor: "pointer", height: "auto", "white-space": "normal", "margin-right": "6px" })
					.text(texte)
					.attr("title", c.ecriture
						? __("Certificat n° {0} de {1}. Ouvrir l’écriture {2}", [c.numero || "?", c.declarant || "", c.ecriture])
						: (c.note || __("Certificat n° {0} de {1}", [c.numero || "?", c.declarant || ""])))
					.on("click", () => c.ecriture
						? frappe.set_route("Form", "Journal Entry", c.ecriture)
						: frappe.set_route("Form", "Retenue Certificate", c.certificat))
					.appendTo(zone);
			});
			frm.layout.message.after(zone);
		});
	},
});
