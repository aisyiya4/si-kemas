    document.addEventListener('DOMContentLoaded', function () {
        const container = document.getElementById('batch-container');
        const addBtn = document.getElementById('add-batch-row');
        const scheduleIdInput = document.getElementById('schedule_id');
        const supplierSelect = document.getElementById('supplier_id');
        const materialSelect = document.getElementById('material_id');
        const poInput = document.getElementById('po_number');

        const poHelpText = document.getElementById('po_help_text');
        const poFulfillmentCard = document.getElementById('po_fulfillment_card');
        const cardPoNumber = document.getElementById('card_po_number');
        const cardPoStatus = document.getElementById('card_po_status');
        const cardPoRcv = document.getElementById('card_po_rcv');
        const cardPoTot = document.getElementById('card_po_tot');
        const cardPoPct = document.getElementById('card_po_pct');
        const cardPoRem = document.getElementById('card_po_rem');
        const cardPoUom = document.getElementById('card_po_uom');
        const cardPoBar = document.getElementById('card_po_bar');
        const overloadWarningCard = document.getElementById('overload_warning_card');
        const overloadExpectedDate = document.getElementById('overload_expected_date');
        const receiptDateInput = document.getElementById('receipt_date');

        const materialDisplayBox = document.getElementById('material_display_box');
        const materialSelectWrapper = document.getElementById('material_select_wrapper');
        const materialNameDisplay = document.getElementById('material_name_display');
        const materialCodeDisplay = document.getElementById('material_code_display');
        const materialUomBadge = document.getElementById('material_uom_badge');
        const btnToggleItem = document.getElementById('btn_toggle_item_dropdown');

        const supplierDisplayBox = document.getElementById('supplier_display_box');
        const supplierSelectWrapper = document.getElementById('supplier_select_wrapper');
        const supplierNameDisplay = document.getElementById('supplier_name_display');
        const btnToggleSupplier = document.getElementById('btn_toggle_supplier_dropdown');

        let schedulesByPo = [];
        try {
            const dataEl = document.getElementById('schedules-by-po-data');
            if (dataEl) schedulesByPo = JSON.parse(dataEl.textContent);
        } catch (e) {}

        const codeField = document.getElementById('material_code');
        const noBatchNote = document.getElementById('no-batch-note');
        const docTotalInput = document.getElementById('delivery_note_total');
        const receiptSupHint = document.getElementById('receipt_supplier_hint');

        const allReceiptSuppliers = [];
        if (supplierSelect) {
            for (let i = 0; i < supplierSelect.options.length; i++) {
                const sOpt = supplierSelect.options[i];
                if (sOpt.value) allReceiptSuppliers.push({ id: sOpt.value, name: sOpt.textContent.trim() });
            }
        }

        function renderReceiptSupplierOptions(list, placeholder, selectedVal) {
            if (!supplierSelect) return;
            supplierSelect.innerHTML = '';
            const firstOpt = document.createElement('option');
            firstOpt.value = '';
            firstOpt.textContent = placeholder;
            supplierSelect.appendChild(firstOpt);
            list.forEach(s => {
                const opt = document.createElement('option');
                opt.value = String(s.id);
                opt.textContent = s.name;
                if (selectedVal && String(s.id) === String(selectedVal)) opt.selected = true;
                supplierSelect.appendChild(opt);
            });
            if (selectedVal) {
                supplierSelect.value = String(selectedVal);
            } else if (list.length === 1) {
                supplierSelect.value = String(list[0].id);
            } else {
                supplierSelect.value = '';
            }
        }

        let config = {};
        try {
            const cfgEl = document.getElementById('receipt-create-config');
            if (cfgEl) config = JSON.parse(cfgEl.textContent);
        } catch (e) {}

        let rowIndex = container ? container.querySelectorAll('.batch-item').length : 1;
        let activeScheduleCap = config.scheduleCap || 150;
        let activeSchedulePackType = config.schedulePackType || "Palet";
        let activeScheduleUom = config.scheduleUom || "Pcs";

        // Hitung estimasi kebutuhan muatan/palet dan kumpulkan batch untuk ringkasan palet campur
        function updateSummary() {
            const docTotal = docTotalInput ? (+docTotalInput.value || 0) : 0;
            const opt = (materialSelect && materialSelect.selectedIndex >= 0) ? materialSelect.options[materialSelect.selectedIndex] : null;
            const hasOpt = opt && opt.value;
            const usesBatch = hasOpt ? (opt.dataset.batch !== '0') : true;
            const usesPallet = hasOpt ? (opt.dataset.pallet !== '0') : true;
            const packType = hasOpt ? (opt.dataset.packType || (usesPallet ? 'Palet' : 'Box')) : activeSchedulePackType;
            const boxCap = hasOpt ? (+opt.dataset.boxCap || 150) : activeScheduleCap;
            const uom = hasOpt ? (opt.dataset.uom || '') : activeScheduleUom;
            const uomStr = uom ? ' ' + uom : '';

            // 1. Kumpulkan daftar batch & kuantiti
            const batchRows = container ? container.querySelectorAll('.batch-item') : [];
            const batchList = [];
            let sumBatchQty = 0;
            batchRows.forEach(row => {
                const val = (row.querySelector('.batch-no')?.value || '').trim();
                const q = parseInt(row.querySelector('.batch-qty')?.value, 10);
                if (val && val !== '-') {
                    if (!isNaN(q) && q > 0) {
                        batchList.push(`${val} (${q.toLocaleString('id-ID')})`);
                        sumBatchQty += q;
                    } else {
                        batchList.push(val);
                    }
                }
            });

            const summaryBatchEl = document.getElementById('summary-batch-list');
            if (summaryBatchEl) {
                if (!usesBatch) {
                    summaryBatchEl.textContent = 'Tanpa nomor batch';
                } else if (batchList.length === 0) {
                    summaryBatchEl.textContent = '— (belum diisi)';
                } else if (batchList.length === 1) {
                    summaryBatchEl.textContent = batchList[0];
                } else {
                    summaryBatchEl.textContent = batchList.join(', ') + ` (${batchList.length} batch campur)`;
                }
            }

            // 2. Standar per barcode
            const summaryCapEl = document.getElementById('summary-pack-cap');
            if (summaryCapEl) {
                summaryCapEl.textContent = `${Number(boxCap).toLocaleString('id-ID')}${uomStr} per barcode`;
            }

            // 3. Total estimasi muatan & palet campur sisa (Cara 1)
            const summaryNeedEl = document.getElementById('summary-total-need');
            const combineToggle = document.getElementById('combine_residual_batches');
            const combineWrapper = document.getElementById('combine-residuals-wrapper');
            if (combineWrapper) {
                if (!usesBatch) {
                    combineWrapper.classList.add('hidden');
                } else {
                    combineWrapper.classList.remove('hidden');
                }
            }

            const combineResiduals = combineToggle ? combineToggle.checked : true;
            const parsedBatches = [];
            batchRows.forEach((row, idx) => {
                const bNo = (row.querySelector('.batch-no')?.value || '').trim() || `Batch #${idx + 1}`;
                const bQty = parseInt(row.querySelector('.batch-qty')?.value, 10);
                if (!isNaN(bQty) && bQty > 0) {
                    parsedBatches.push({ no: bNo, qty: bQty, index: idx + 1 });
                }
            });

            // Update status visual kartu toggle secara instan saat diklik
            const cardLabel = document.getElementById('combine-label-card');
            const statusBadge = document.getElementById('combine-status-badge');

            if (combineResiduals) {
                if (cardLabel) cardLabel.className = 'flex items-center gap-3 cursor-pointer p-3 rounded-xl border border-dashed border-utama/30 bg-utama/5 hover:bg-utama/10 transition';
                if (statusBadge) {
                    statusBadge.className = 'inline-flex items-center gap-1 rounded-full bg-utama/10 px-2 py-0.5 text-[10px] font-bold text-utama';
                    statusBadge.textContent = '● Aktif';
                }
            } else {
                if (cardLabel) cardLabel.className = 'flex items-center gap-3 cursor-pointer p-3 rounded-xl border border-dashed border-amber-300 bg-amber-50/60 hover:bg-amber-100/50 transition';
                if (statusBadge) {
                    statusBadge.className = 'inline-flex items-center gap-1 rounded-full bg-amber-200 px-2 py-0.5 text-[10px] font-bold text-amber-800';
                    statusBadge.textContent = '○ Nonaktif';
                }
            }

            if (summaryNeedEl) {
                if (docTotal <= 0 || boxCap <= 0) {
                    summaryNeedEl.textContent = '—';
                } else if (parsedBatches.length > 1 && usesBatch) {
                    if (combineResiduals) {
                        let fullCount = 0;
                        let remTotal = 0;
                        parsedBatches.forEach(b => {
                            fullCount += Math.floor(b.qty / boxCap);
                            remTotal += (b.qty % boxCap);
                        });
                        const mixedCount = Math.ceil(remTotal / boxCap);
                        const totalPallets = fullCount + mixedCount;
                        if (mixedCount > 0) {
                            summaryNeedEl.innerHTML = `<b class="text-base font-bold text-utama">${totalPallets} ${packType}</b> <span class="text-xs text-gray-600 font-normal">(${fullCount} palet utuh + ${mixedCount} palet campur sisa [${remTotal}${uomStr}])</span>`;
                        } else {
                            summaryNeedEl.innerHTML = `<b class="text-base font-bold text-utama">${totalPallets} ${packType}</b> <span class="text-xs text-gray-600 font-normal">(${fullCount} palet utuh)</span>`;
                        }
                    } else {
                        let totalSeparated = 0;
                        let detailParts = [];
                        parsedBatches.forEach((b, i) => {
                            const pCount = Math.ceil(b.qty / boxCap);
                            totalSeparated += pCount;
                            detailParts.push(`${b.no}: ${pCount} palet`);
                        });
                        summaryNeedEl.innerHTML = `<b class="text-base font-bold text-amber-700">${totalSeparated} ${packType}</b> <span class="text-xs text-amber-800 font-normal">(${detailParts.join(' + ')} — Terpisah tanpa gabung)</span>`;
                    }
                } else {
                    const n = Math.ceil(docTotal / boxCap);
                    const last = docTotal - boxCap * (n - 1);
                    if (!combineResiduals && usesBatch) {
                        summaryNeedEl.innerHTML = n > 1 
                            ? `<b class="text-base font-bold text-amber-700">${n} ${packType}</b> <span class="text-xs text-amber-800 font-normal">(${n - 1} × ${boxCap} + 1 × ${last}${uomStr} — Batch tunggal terpisah)</span>` 
                            : `<b class="text-base font-bold text-amber-700">1 ${packType}</b> <span class="text-xs text-amber-800 font-normal">(${docTotal}${uomStr})</span>`;
                    } else {
                        summaryNeedEl.innerHTML = n > 1 
                            ? `<b class="text-base font-bold text-utama">${n} ${packType}</b> <span class="text-xs text-gray-600 font-normal">(${n - 1} × ${boxCap} + 1 × ${last}${uomStr})</span>` 
                            : `<b class="text-base font-bold text-utama">1 ${packType}</b> <span class="text-xs text-gray-600 font-normal">(${docTotal}${uomStr})</span>`;
                    }
                }
            }

            // Hitung kebutuhan slot palet untuk alokasi multi-palet
            let totalPalletsNeeded = 1;
            if (docTotal > 0 && boxCap > 0) {
                if (parsedBatches.length > 1 && usesBatch) {
                    if (combineResiduals) {
                        let fullCount = 0;
                        let remTotal = 0;
                        parsedBatches.forEach(b => {
                            fullCount += Math.floor(b.qty / boxCap);
                            remTotal += (b.qty % boxCap);
                        });
                        totalPalletsNeeded = fullCount + Math.ceil(remTotal / boxCap);
                    } else {
                        let totalSeparated = 0;
                        parsedBatches.forEach(b => {
                            totalSeparated += Math.ceil(b.qty / boxCap);
                        });
                        totalPalletsNeeded = totalSeparated;
                    }
                } else {
                    totalPalletsNeeded = Math.ceil(docTotal / boxCap);
                }
            }
            totalPalletsNeeded = Math.max(1, totalPalletsNeeded);
            if (typeof renderPalletSlots === 'function') {
                renderPalletSlots(totalPalletsNeeded, boxCap, usesPallet, packType, uomStr);
            }
        }

        function updateRowCalculation() {
            updateSummary();
        }

        // Tampilkan/sembunyikan tombol hapus baris & update badge nomor urut serta indeks form name
        function updateBatchBadges() {
            if (!container) return;
            const rows = container.querySelectorAll('.batch-item');
            rows.forEach((row, idx) => {
                const badge = row.querySelector('.batch-index-badge');
                if (badge) badge.textContent = '#' + (idx + 1);
                const btn = row.querySelector('.remove-batch-row');
                if (btn) btn.classList.toggle('hidden', rows.length === 1);
                row.querySelectorAll('input').forEach(input => {
                    const name = input.getAttribute('name');
                    if (name) {
                        input.setAttribute('name', name.replace(/\[\d+\]/, '[' + idx + ']'));
                    }
                });
            });
        }

        function toggleRemoveButtons() {
            updateBatchBadges();
        }

        // Mode barang (pakai batch atau tanpa batch)
        function applyMaterialMode(isChange) {
            if (!materialSelect) return;
            const opt = materialSelect.options[materialSelect.selectedIndex];
            const code = opt ? (opt.dataset.code || '') : '';
            const usesBatch = !opt || opt.dataset.batch !== '0';  // default: pakai batch
            const usesPallet = !opt || opt.dataset.pallet !== '0';
            const packType = opt ? (opt.dataset.packType || (usesPallet ? 'Palet' : 'Box')) : (usesPallet ? 'Palet' : 'Box');
            const defaultCap = opt ? (+opt.dataset.boxCap || 0) : 0;

            if (opt && opt.value) {
                activeScheduleCap = +opt.dataset.boxCap || 150;
                activeSchedulePackType = opt.dataset.packType || (usesPallet ? 'Palet' : 'Box');
                activeScheduleUom = opt.dataset.uom || 'Pcs';
            }

            if (codeField) codeField.value = code;

            if (noBatchNote) {
                const hideNote = (usesBatch && usesPallet) || !opt || !opt.value;
                noBatchNote.classList.toggle('hidden', hideNote);
                if (!usesBatch && !usesPallet) {
                    noBatchNote.textContent = '✓ Barang ini tanpa nomor batch & tidak disimpan di atas palet (mis. Isolasi / Kabelties).';
                } else if (!usesBatch) {
                    noBatchNote.textContent = '✓ Barang ini tanpa nomor batch.';
                } else if (!usesPallet) {
                    noBatchNote.textContent = '✓ Barang ini tidak disimpan di atas palet.';
                }
            }

            const noBatchAlert = document.getElementById('no-batch-alert');
            if (noBatchAlert) noBatchAlert.classList.toggle('hidden', usesBatch || !opt || !opt.value);
            if (container) container.classList.toggle('hidden', !usesBatch && !!(opt && opt.value));
            if (addBtn) addBtn.classList.toggle('hidden', !usesBatch);

            const titleEl = document.getElementById('batch-section-title');
            if (titleEl) {
                titleEl.textContent = usesBatch ? 'Nomor Batch Barang Masuk' : 'Rincian Muatan';
            }
            const subtitleEl = document.getElementById('batch-section-subtitle');
            if (subtitleEl) {
                if (usesBatch) {
                    subtitleEl.textContent = '';
                    subtitleEl.classList.add('hidden');
                } else {
                    subtitleEl.textContent = 'Barang tanpa batch. Muatan dihitung otomatis sesuai standar kapasitas.';
                    subtitleEl.classList.remove('hidden');
                }
            }

            const submitBtnLabel = document.getElementById('btn-submit-label');
            if (submitBtnLabel) {
                if (!usesPallet) {
                    submitBtnLabel.textContent = 'Simpan Penerimaan & Cetak Barcode';
                } else {
                    submitBtnLabel.textContent = 'Simpan Penerimaan & Lanjut Cetak Barcode';
                }
            }

            const hasSchedule = scheduleIdInput && scheduleIdInput.value;
            if (!hasSchedule && supplierSelect) {
                if (!opt || !opt.value) {
                    renderReceiptSupplierOptions(allReceiptSuppliers, '— pilih supplier —', '');
                    if (receiptSupHint) receiptSupHint.classList.add('hidden');
                } else {
                    let supIds = [];
                    try { supIds = JSON.parse(opt.dataset.suppliers || '[]'); } catch (e) {}
                    const defaultId = opt.dataset.supplier || '';
                    const initialSupplierId = String(config.initialSupplierId || "");

                    if (supIds.length > 0) {
                        const idSet = new Set(supIds.map(String));
                        const filtered = allReceiptSuppliers.filter(s => idSet.has(String(s.id)));
                        if (filtered.length > 0) {
                            let chosenVal = '';
                            if (filtered.length === 1) {
                                chosenVal = String(filtered[0].id);
                            } else {
                                // Supplier lebih dari 1: PASTIKAN DROPDOWN DEFAULT-NYA KOSONG!
                                if (!isChange && initialSupplierId && idSet.has(String(initialSupplierId))) {
                                    chosenVal = initialSupplierId;
                                } else {
                                    chosenVal = '';
                                }
                            }

                            const ph = filtered.length > 1
                                ? '— pilih salah satu (' + filtered.length + ' supplier tersedia) —'
                                : '— pilih supplier —';
                            renderReceiptSupplierOptions(filtered, ph, chosenVal);

                            if (receiptSupHint) {
                                if (filtered.length > 1) {
                                    receiptSupHint.innerHTML = '<span class="inline-flex items-center gap-1 font-semibold text-amber-700"><span class="h-1.5 w-1.5 rounded-full bg-amber-500"></span>Item ini memiliki ' + filtered.length + ' supplier terdaftar. Silakan pilih supplier.</span>';
                                } else {
                                    receiptSupHint.innerHTML = '<span class="inline-flex items-center gap-1 font-medium text-emerald-700"><span class="h-1.5 w-1.5 rounded-full bg-emerald-500"></span>Supplier otomatis disesuaikan dari master data item.</span>';
                                }
                                receiptSupHint.classList.remove('hidden');
                            }
                        } else {
                            const chosenVal = (!isChange && initialSupplierId) ? initialSupplierId : (allReceiptSuppliers.length === 1 ? String(allReceiptSuppliers[0].id) : '');
                            const ph = allReceiptSuppliers.length > 1 ? '— pilih salah satu (' + allReceiptSuppliers.length + ' supplier tersedia) —' : '— pilih supplier —';
                            renderReceiptSupplierOptions(allReceiptSuppliers, ph, chosenVal);
                            if (receiptSupHint) receiptSupHint.classList.add('hidden');
                        }
                    } else {
                        const chosenVal = (!isChange && initialSupplierId) ? initialSupplierId : (allReceiptSuppliers.length === 1 ? String(allReceiptSuppliers[0].id) : '');
                        const ph = allReceiptSuppliers.length > 1 ? '— pilih salah satu (' + allReceiptSuppliers.length + ' supplier tersedia) —' : '— pilih supplier —';
                        renderReceiptSupplierOptions(allReceiptSuppliers, ph, chosenVal);
                        if (receiptSupHint) receiptSupHint.classList.add('hidden');
                    }
                }
            }

            if (container) {
                container.querySelectorAll('.batch-item').forEach(function (row) {
                    const batchNo = row.querySelector('.batch-no');
                    if (batchNo) {
                        batchNo.required = usesBatch;
                        if (!usesBatch) {
                            batchNo.value = '-';
                        } else if (batchNo.value === '-') {
                            batchNo.value = '';
                        }
                    }
                });
                if (!usesBatch) {
                    const extra = container.querySelectorAll('.batch-item');
                    extra.forEach(function (row, i) { if (i > 0) row.remove(); });
                }
            }
            if (addBtn) addBtn.classList.toggle('hidden', !usesBatch);
            updateBatchBadges();
            updateSummary();
        }

        // Hitung & tampilkan progres PO: Total PO, sudah diterima, sisa, serta pratinjau setelah input ini
        function updatePoFulfillmentPreview() {
            if (!poFulfillmentCard || poFulfillmentCard.dataset.plannedQty === undefined) return;
            const fmt = function (n) { return Number(n || 0).toLocaleString('id-ID'); };
            const planned = parseInt(poFulfillmentCard.dataset.plannedQty, 10) || 0;
            const received = parseInt(poFulfillmentCard.dataset.baseReceived, 10) || 0;
            const remaining = Math.max(0, planned - received);
            const pct = planned ? Math.min(100, Math.round((received / planned) * 1000) / 10) : 0;

            if (cardPoTot) cardPoTot.textContent = fmt(planned);
            if (cardPoRcv) cardPoRcv.textContent = fmt(received);
            if (cardPoRem) cardPoRem.textContent = fmt(remaining);
            if (cardPoPct) cardPoPct.textContent = pct;
            if (cardPoBar) cardPoBar.style.width = pct + '%';
            if (cardPoStatus) {
                const st = poFulfillmentCard.dataset.baseStatus || 'dijadwalkan';
                const lbl = poFulfillmentCard.dataset.baseStatusLabel || (st === 'parsial' ? 'Sebagian Diterima' : 'Menunggu PO');
                const dot = document.getElementById('card_po_status_dot');
                const txt = document.getElementById('card_po_status_text');

                let badgeCls = 'inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-bold border shadow-2xs transition-all ';
                let dotCls = 'h-1.5 w-1.5 rounded-full ';

                if (st === 'parsial') {
                    badgeCls += 'bg-amber-100 text-amber-800 border-amber-200/90 dark:bg-amber-900/40 dark:text-amber-300 dark:border-amber-700/60';
                    dotCls += 'bg-amber-500';
                } else if (st === 'barang_datang') {
                    badgeCls += 'bg-blue-100 text-blue-800 border-blue-200/90 dark:bg-blue-900/40 dark:text-blue-300 dark:border-blue-700/60';
                    dotCls += 'bg-blue-500';
                } else if (st === 'selesai') {
                    badgeCls += 'bg-emerald-100 text-emerald-800 border-emerald-200/90 dark:bg-emerald-900/40 dark:text-emerald-300 dark:border-emerald-700/60';
                    dotCls += 'bg-emerald-500';
                } else {
                    badgeCls += 'bg-gray-100 text-gray-700 border-gray-200 dark:bg-gray-700 dark:text-gray-300 dark:border-gray-600';
                    dotCls += 'bg-gray-400';
                }

                cardPoStatus.className = badgeCls;
                if (dot) dot.className = dotCls;
                if (txt) {
                    txt.textContent = lbl;
                } else {
                    cardPoStatus.textContent = lbl;
                }
            }

            // Pratinjau kuantiti yang sedang diinput (Total Surat Jalan)
            let incoming = docTotalInput ? (+docTotalInput.value || 0) : 0;
            const previewEl = document.getElementById('card_po_preview');
            if (previewEl) {
                if (incoming > 0) {
                    const after = remaining - incoming;
                    if (after === 0) {
                        const isSplit = poFulfillmentCard && poFulfillmentCard.dataset.isSplit === 'true';
                        previewEl.innerHTML = 'Setelah input ini: sisa PO <b class="text-emerald-700 font-bold">0 (Lengkap / Selesai 100%)</b> ✓' +
                            (isSplit
                                ? '<div class="mt-1.5 text-[11px] text-emerald-800 font-medium bg-emerald-50 rounded-lg px-2.5 py-1.5 border border-emerald-200/80 leading-relaxed">✨ <b>Otomatis:</b> Seluruh kuantiti PO terpenuhi pada kedatangan ini. Semua jadwal kedatangan untuk PO ini otomatis diselesaikan.</div>'
                                : '');
                    } else if (after > 0) {
                        previewEl.innerHTML = 'Setelah input ini: sisa PO <b class="text-amber-700 font-bold">' + fmt(after) + ' ' + (cardPoUom ? cardPoUom.textContent : '') + '</b>';
                    } else {
                        previewEl.innerHTML = '<div class="mt-1 flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-[11px] font-semibold text-rose-700 leading-snug">' +
                            '<svg class="h-4 w-4 shrink-0 text-rose-500" fill="currentColor" viewBox="0 0 20 20"><path fill-rule="evenodd" d="M8.257 3.099c.765-1.36 2.722-1.36 3.486 0l5.58 9.92c.75 1.334-.213 2.98-1.742 2.98H4.42c-1.53 0-2.493-1.646-1.743-2.98l5.58-9.92zM11 13a1 1 0 11-2 0 1 1 0 012 0zm-1-8a1 1 0 00-1 1v3a1 1 0 002 0V6a1 1 0 00-1-1z" clip-rule="evenodd"/></svg>' +
                            '<span>Melebihi sisa PO sebesar ' + fmt(-after) + ' ' + (cardPoUom ? cardPoUom.textContent : '') + '</span>' +
                            '</div>';
                    }
                    if (docTotalInput) {
                        if (after < 0) {
                            docTotalInput.classList.add('border-rose-400', 'bg-rose-50/20');
                        } else {
                            docTotalInput.classList.remove('border-rose-400', 'bg-rose-50/20');
                        }
                    }
                    previewEl.classList.remove('hidden');
                } else {
                    if (docTotalInput) docTotalInput.classList.remove('border-rose-400', 'bg-rose-50/20');
                    previewEl.classList.add('hidden');
                }
            }
        }

        // Otomatis isi item, supplier, dan sisa PO saat Nomor PO diisi (BUKAN DROPDOWN)
        const poEmptyPlaceholder = document.getElementById('po_empty_placeholder');

        function handlePoChange() {
            if (!poInput) return;
            const raw = (poInput.value || '').trim().toUpperCase();
            if (!raw) {
                if (scheduleIdInput) scheduleIdInput.value = '';
                if (poFulfillmentCard) poFulfillmentCard.classList.add('hidden');
                if (poEmptyPlaceholder) poEmptyPlaceholder.classList.remove('hidden');
                if (overloadWarningCard) overloadWarningCard.classList.add('hidden');
                if (materialDisplayBox) materialDisplayBox.classList.add('hidden');
                if (materialSelectWrapper) materialSelectWrapper.classList.remove('hidden');
                if (supplierDisplayBox) supplierDisplayBox.classList.add('hidden');
                if (supplierSelectWrapper) supplierSelectWrapper.classList.remove('hidden');
                if (btnToggleItem) btnToggleItem.classList.add('hidden');
                if (btnToggleSupplier) btnToggleSupplier.classList.add('hidden');
                if (poHelpText) {
                    poHelpText.textContent = 'Ketik nomor PO untuk mengisi otomatis item, supplier, dan sisa kuantiti.';
                    poHelpText.className = 'mt-1 text-[11px] text-gray-500';
                }
                return;
            }

            const currentSchedId = scheduleIdInput ? scheduleIdInput.value : '';
            let match = null;
            if (currentSchedId) {
                match = schedulesByPo.find(function (s) {
                    return String(s.schedule_id) === String(currentSchedId) && (s.po_number || '').trim().toUpperCase() === raw;
                });
            }
            if (!match) {
                match = schedulesByPo.find(function (s) {
                    return (s.po_number || '').trim().toUpperCase() === raw;
                });
            }

            if (match) {
                if (match.default_box_capacity) activeScheduleCap = +match.default_box_capacity || 150;
                if (match.packaging_type) activeSchedulePackType = match.packaging_type;
                if (match.material_uom) activeScheduleUom = match.material_uom;
                if (scheduleIdInput) scheduleIdInput.value = match.schedule_id;
                if (materialSelect) materialSelect.value = String(match.material_id);
                if (supplierSelect) supplierSelect.value = String(match.supplier_id);
                if (codeField) codeField.value = match.material_code;

                // TAMPILKAN TEKS DISPLAY OTOMATIS: BUKAN DROPDOWN NAMA ITEM
                if (materialNameDisplay) materialNameDisplay.textContent = match.material_name + ' (' + match.material_uom + ')';
                if (materialCodeDisplay) materialCodeDisplay.textContent = 'Kode: ' + match.material_code;
                if (materialUomBadge) materialUomBadge.textContent = match.material_uom;
                if (materialDisplayBox) materialDisplayBox.classList.remove('hidden');
                if (materialSelectWrapper) materialSelectWrapper.classList.add('hidden');
                if (btnToggleItem) btnToggleItem.classList.remove('hidden');

                // TAMPILKAN TEKS DISPLAY SUPPLIER OTOMATIS
                if (supplierNameDisplay) supplierNameDisplay.textContent = match.supplier_name;
                if (supplierDisplayBox) supplierDisplayBox.classList.remove('hidden');
                if (supplierSelectWrapper) supplierSelectWrapper.classList.add('hidden');
                if (btnToggleSupplier) btnToggleSupplier.classList.remove('hidden');

                // TAMPILKAN KARTU PROGRESS REALTIME PO
                if (poEmptyPlaceholder) poEmptyPlaceholder.classList.add('hidden');
                if (cardPoNumber) cardPoNumber.textContent = match.po_number;
                if (cardPoUom) cardPoUom.textContent = match.material_uom;
                if (poFulfillmentCard) {
                    poFulfillmentCard.dataset.plannedQty = match.planned_qty;
                    poFulfillmentCard.dataset.baseReceived = match.total_received;
                    poFulfillmentCard.dataset.baseStatus = match.status;
                    poFulfillmentCard.dataset.baseStatusLabel = match.status_label;
                    poFulfillmentCard.dataset.isSplit = match.is_split ? 'true' : 'false';
                    poFulfillmentCard.classList.remove('hidden');
                }
                updatePoFulfillmentPreview();

                if (poHelpText) {
                    poHelpText.innerHTML = '<span class="text-emerald-700 font-medium flex items-center gap-1"><svg class="h-3.5 w-3.5" viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z" clip-rule="evenodd"/></svg>PO terdaftar: ' + match.material_name + ' (' + match.supplier_name + ')</span>';
                }

                // Cek apakah tanggal terima lebih cepat dari jadwal PO (Peringatan Risiko Overload)
                checkOverloadAlert(match.expected_date, match.expected_date_formatted);

                applyMaterialMode(false);
            } else {
                // PO baru atau belum terdaftar di jadwal -> fallback ke dropdown manual
                if (scheduleIdInput) scheduleIdInput.value = '';
                if (poFulfillmentCard) poFulfillmentCard.classList.add('hidden');
                if (poEmptyPlaceholder) poEmptyPlaceholder.classList.remove('hidden');
                if (overloadWarningCard) overloadWarningCard.classList.add('hidden');
                if (materialDisplayBox) materialDisplayBox.classList.add('hidden');
                if (materialSelectWrapper) materialSelectWrapper.classList.remove('hidden');
                if (supplierDisplayBox) supplierDisplayBox.classList.add('hidden');
                if (supplierSelectWrapper) supplierSelectWrapper.classList.remove('hidden');
                if (btnToggleItem) btnToggleItem.classList.add('hidden');
                if (btnToggleSupplier) btnToggleSupplier.classList.add('hidden');
                if (poHelpText) {
                    poHelpText.innerHTML = '<span class="text-amber-700 font-medium">PO belum terdaftar di jadwal. Silakan pilih item & supplier dari dropdown di bawah.</span>';
                }
            }
        }

        function checkOverloadAlert(expectedDateStr, expectedDateFormatted) {
            if (!overloadWarningCard) return;
            const rDate = receiptDateInput ? (receiptDateInput.value || '').trim() : '';
            if (expectedDateStr && rDate && rDate < expectedDateStr) {
                if (overloadExpectedDate) overloadExpectedDate.textContent = expectedDateFormatted || expectedDateStr;
                overloadWarningCard.classList.remove('hidden');
            } else {
                overloadWarningCard.classList.add('hidden');
            }
        }

        if (poInput) {
            poInput.addEventListener('input', handlePoChange);
            poInput.addEventListener('change', handlePoChange);
        }

        if (receiptDateInput) {
            receiptDateInput.addEventListener('change', function () {
                const currentSchedId = scheduleIdInput ? scheduleIdInput.value : '';
                const raw = (poInput ? poInput.value : '').trim().toUpperCase();
                const match = schedulesByPo.find(function (s) {
                    return (currentSchedId && String(s.schedule_id) === String(currentSchedId)) || ((s.po_number || '').trim().toUpperCase() === raw);
                });
                if (match) {
                    checkOverloadAlert(match.expected_date, match.expected_date_formatted);
                }
            });
        }

        if (btnToggleItem) {
            btnToggleItem.addEventListener('click', function () {
                materialDisplayBox.classList.add('hidden');
                materialSelectWrapper.classList.remove('hidden');
                btnToggleItem.classList.add('hidden');
            });
        }
        if (btnToggleSupplier) {
            btnToggleSupplier.addEventListener('click', function () {
                supplierDisplayBox.classList.add('hidden');
                supplierSelectWrapper.classList.remove('hidden');
                btnToggleSupplier.classList.add('hidden');
            });
        }

        if (materialSelect) {
            materialSelect.addEventListener('change', function () {
                const opt = materialSelect.options[materialSelect.selectedIndex];
                if (opt && opt.value) {
                    if (materialNameDisplay) materialNameDisplay.textContent = opt.dataset.name + ' (' + opt.dataset.uom + ')';
                    if (materialCodeDisplay) materialCodeDisplay.textContent = 'Kode: ' + opt.dataset.code;
                    if (materialUomBadge) materialUomBadge.textContent = opt.dataset.uom;
                    if (codeField) codeField.value = opt.dataset.code;
                }
                applyMaterialMode(true);
            });
        }

        // Validasi kesamaan Qty saat submit formulir & pastikan seluruh teks uppercase
        const form = document.querySelector('form');
        if (form) {
            form.addEventListener('input', function (e) {
                const el = e.target;
                if (el && el.tagName === 'INPUT' && (!el.type || el.type === 'text')) {
                    const start = el.selectionStart;
                    const end = el.selectionEnd;
                    const upper = el.value.toUpperCase();
                    if (el.value !== upper) {
                        el.value = upper;
                        try { el.setSelectionRange(start, end); } catch (_) {}
                    }
                }
            });
            form.addEventListener('submit', function (e) {
                form.querySelectorAll('input').forEach(function (el) {
                    if (!el.type || el.type === 'text') {
                        el.value = (el.value || '').toUpperCase();
                    }
                });
                const docTotal = +docTotalInput?.value || 0;
                if (docTotal <= 0) {
                    e.preventDefault();
                    alert('Total Qty Penerimaan (Surat Jalan) harus diisi lebih dari 0.');
                    if (docTotalInput) docTotalInput.focus();
                    return;
                }

                const hasSchedule = scheduleIdInput && scheduleIdInput.value;
                if (!hasSchedule && supplierSelect && !supplierSelect.value) {
                    e.preventDefault();
                    alert('Silakan pilih Supplier terlebih dahulu.');
                    if (supplierSelectWrapper && supplierSelectWrapper.classList.contains('hidden')) {
                        supplierDisplayBox?.classList.add('hidden');
                        supplierSelectWrapper.classList.remove('hidden');
                        btnToggleSupplier?.classList.add('hidden');
                    }
                    supplierSelect.focus();
                    return;
                }

                const opt = materialSelect ? materialSelect.options[materialSelect.selectedIndex] : null;
                const usesBatch = !opt || opt.dataset.batch !== '0';
                if (usesBatch && container) {
                    const batchInputs = container.querySelectorAll('.batch-no');
                    let hasBatch = false;
                    batchInputs.forEach(inp => {
                        if ((inp.value || '').trim()) hasBatch = true;
                    });
                    if (!hasBatch) {
                        e.preventDefault();
                        alert('Minimal satu Nomor Batch wajib diisi.');
                        const firstInp = container.querySelector('.batch-no');
                        if (firstInp) firstInp.focus();
                        return;
                    }

                    // Validasi kesesuaian akumulasi Qty batch dengan Total Surat Jalan jika diisi
                    const rows = container.querySelectorAll('.batch-item');
                    let sumBatches = 0;
                    let anyQtyFilled = false;
                    rows.forEach(r => {
                        const q = parseInt(r.querySelector('.batch-qty')?.value, 10);
                        if (!isNaN(q) && q > 0) {
                            sumBatches += q;
                            anyQtyFilled = true;
                        }
                    });
                    if (anyQtyFilled && sumBatches !== docTotal) {
                        e.preventDefault();
                        alert(`Total akumulasi Qty batch (${sumBatches.toLocaleString('id-ID')}) tidak sama dengan Total Qty Surat Jalan (${docTotal.toLocaleString('id-ID')}). Mohon sesuaikan.`);
                        return;
                    }
                }

                // Alert konfirmasi jika kuantiti penerimaan melebihi sisa PO
                if (poFulfillmentCard && !poFulfillmentCard.classList.contains('hidden')) {
                    const planned = parseInt(poFulfillmentCard.dataset.plannedQty, 10) || 0;
                    const received = parseInt(poFulfillmentCard.dataset.baseReceived, 10) || 0;
                    const remaining = Math.max(0, planned - received);
                    const uom = (cardPoUom?.textContent || '').trim() || 'Pcs';

                    if (planned > 0 && docTotal > remaining) {
                        const excess = docTotal - remaining;
                        const confirmMsg = `PERHATIAN:\n\nKuantiti penerimaan (${docTotal.toLocaleString('id-ID')} ${uom}) MELEBIHI sisa PO (${remaining.toLocaleString('id-ID')} ${uom}) sebesar ${excess.toLocaleString('id-ID')} ${uom}.\n\nApakah Anda yakin angka ini sudah sesuai fisik Surat Jalan?`;
                        if (!confirm(confirmMsg)) {
                            e.preventDefault();
                            if (docTotalInput) {
                                docTotalInput.focus();
                                docTotalInput.select();
                            }
                            return;
                        }
                    }
                }
            });
        }

        let isSyncing = false;

        // 1. Sinkronisasi dari Total Qty Surat Jalan ke Qty Batch
        function syncBatchesFromDocTotal() {
            if (isSyncing || !container || !docTotalInput) return;
            isSyncing = true;
            try {
                const docTotal = parseInt(docTotalInput.value, 10);
                const rows = container.querySelectorAll('.batch-item');
                if (rows.length === 1) {
                    const singleQty = rows[0].querySelector('.batch-qty');
                    if (singleQty) {
                        singleQty.value = (!isNaN(docTotal) && docTotal > 0) ? docTotal : '';
                    }
                } else if (rows.length > 1 && !isNaN(docTotal) && docTotal > 0) {
                    let sumPrior = 0;
                    for (let i = 0; i < rows.length - 1; i++) {
                        const val = parseInt(rows[i].querySelector('.batch-qty')?.value, 10);
                        if (!isNaN(val) && val > 0) sumPrior += val;
                    }
                    const lastQty = rows[rows.length - 1].querySelector('.batch-qty');
                    if (lastQty) {
                        const rem = docTotal - sumPrior;
                        lastQty.value = rem >= 0 ? rem : 0;
                    }
                }
            } finally {
                isSyncing = false;
            }
            updateSummary();
            updatePoFulfillmentPreview();
        }

        // 2. Sinkronisasi dari Qty Batch ke Total Qty Surat Jalan (Dua arah dinamis)
        function syncDocTotalFromBatches(editedInput) {
            if (isSyncing || !container || !docTotalInput) return;
            isSyncing = true;
            try {
                const rows = container.querySelectorAll('.batch-item');
                const docTotal = parseInt(docTotalInput.value, 10);

                if (rows.length > 1 && editedInput && !isNaN(docTotal) && docTotal > 0) {
                    const lastRow = rows[rows.length - 1];
                    const lastQtyInput = lastRow.querySelector('.batch-qty');
                    if (editedInput !== lastQtyInput) {
                        let sumOther = 0;
                        rows.forEach(r => {
                            const inp = r.querySelector('.batch-qty');
                            if (inp !== lastQtyInput) {
                                const v = parseInt(inp?.value, 10);
                                if (!isNaN(v) && v > 0) sumOther += v;
                            }
                        });
                        const rem = docTotal - sumOther;
                        if (rem >= 0) {
                            if (lastQtyInput) lastQtyInput.value = rem;
                        } else {
                            let totalSum = 0;
                            rows.forEach(r => {
                                const v = parseInt(r.querySelector('.batch-qty')?.value, 10);
                                if (!isNaN(v) && v > 0) totalSum += v;
                            });
                            docTotalInput.value = totalSum > 0 ? totalSum : '';
                        }
                    } else {
                        let totalSum = 0;
                        rows.forEach(r => {
                            const v = parseInt(r.querySelector('.batch-qty')?.value, 10);
                            if (!isNaN(v) && v > 0) totalSum += v;
                        });
                        docTotalInput.value = totalSum > 0 ? totalSum : '';
                    }
                } else {
                    let totalSum = 0;
                    let anyFilled = false;
                    rows.forEach(r => {
                        const v = parseInt(r.querySelector('.batch-qty')?.value, 10);
                        if (!isNaN(v) && v > 0) {
                            totalSum += v;
                            anyFilled = true;
                        }
                    });
                    docTotalInput.value = anyFilled ? totalSum : '';
                }
            } finally {
                isSyncing = false;
            }
            updateSummary();
            updatePoFulfillmentPreview();
        }

        if (docTotalInput) {
            docTotalInput.addEventListener('input', syncBatchesFromDocTotal);
            docTotalInput.addEventListener('change', syncBatchesFromDocTotal);
        }

        const combineResidualsToggle = document.getElementById('combine_residual_batches');
        if (combineResidualsToggle) {
            combineResidualsToggle.addEventListener('change', updateSummary);
        }

        if (container) {
            container.addEventListener('input', function (e) {
                if (e.target.classList.contains('batch-qty')) {
                    syncDocTotalFromBatches(e.target);
                } else if (e.target.classList.contains('batch-no')) {
                    updateSummary();
                }
            });
            container.addEventListener('change', function (e) {
                if (e.target.classList.contains('batch-qty')) {
                    syncDocTotalFromBatches(e.target);
                }
            });

            container.addEventListener('click', function (e) {
                const btn = e.target.closest('.remove-batch-row');
                if (btn) {
                    btn.closest('.batch-item').remove();
                    updateBatchBadges();
                    syncDocTotalFromBatches();
                    updateSummary();
                }
            });
        }

        // Tambah batch baru untuk palet campur
        if (addBtn) {
            addBtn.addEventListener('click', function () {
                if (!container) return;
                const firstRow = container.querySelector('.batch-item');
                if (!firstRow) return;
                const newRow = firstRow.cloneNode(true);
                newRow.querySelectorAll('input').forEach(input => {
                    input.value = '';
                });
                const remBtn = newRow.querySelector('.remove-batch-row');
                if (remBtn) remBtn.classList.remove('hidden');
                container.appendChild(newRow);
                if (window.initSteppers) window.initSteppers(newRow);
                updateBatchBadges();

                // Hitung sisa kuantiti surat jalan untuk dialokasikan ke batch baru
                const docTotal = parseInt(docTotalInput?.value, 10);
                if (!isNaN(docTotal) && docTotal > 0) {
                    const rows = container.querySelectorAll('.batch-item');
                    if (rows.length === 2) {
                        // Jika baru menambah batch ke-2, otomatis bagi rata total kuantiti (misal 1000 -> 500 & 500)
                        const half1 = Math.floor(docTotal / 2);
                        const half2 = docTotal - half1;
                        rows[0].querySelector('.batch-qty').value = half1;
                        newRow.querySelector('.batch-qty').value = half2;
                    } else {
                        let existingSum = 0;
                        for (let i = 0; i < rows.length - 1; i++) {
                            const v = parseInt(rows[i].querySelector('.batch-qty')?.value, 10);
                            if (!isNaN(v) && v > 0) existingSum += v;
                        }
                        const rem = docTotal - existingSum;
                        const newQtyInp = newRow.querySelector('.batch-qty');
                        if (newQtyInp && rem > 0) {
                            newQtyInp.value = rem;
                        }
                    }
                }

                updateSummary();
                const newInp = newRow.querySelector('.batch-no');
                if (newInp) newInp.focus();
            });
        }

        // Toggle Centang Semua Checklist Pemeriksaan
        const btnCheckAll = document.getElementById('btn-check-all-checks');
        if (btnCheckAll) {
            function syncCheckAllButton() {
                const checkItems = document.querySelectorAll('.checklist-item');
                if (!checkItems.length) return;
                const allChecked = Array.from(checkItems).every(cb => cb.checked);
                const span = btnCheckAll.querySelector('span');
                if (span) {
                    span.textContent = allChecked ? 'Hapus Centang Semua' : 'Centang Semua Sesuai';
                }
                btnCheckAll.classList.toggle('border-emerald-300', !allChecked);
                btnCheckAll.classList.toggle('bg-emerald-50', !allChecked);
                btnCheckAll.classList.toggle('text-emerald-800', !allChecked);
                btnCheckAll.classList.toggle('border-gray-300', allChecked);
                btnCheckAll.classList.toggle('bg-gray-100', allChecked);
                btnCheckAll.classList.toggle('text-gray-700', allChecked);
            }

            btnCheckAll.addEventListener('click', function () {
                const checkItems = document.querySelectorAll('.checklist-item');
                const allChecked = Array.from(checkItems).every(cb => cb.checked);
                checkItems.forEach(cb => {
                    cb.checked = !allChecked;
                    cb.dispatchEvent(new Event('change', { bubbles: true }));
                });
                syncCheckAllButton();
            });

            document.querySelectorAll('.checklist-item').forEach(cb => {
                cb.addEventListener('change', syncCheckAllButton);
            });

            syncCheckAllButton();
        }

        // Auto format Nomor Polisi Kendaraan (cth: L2516KJ -> L 2516 KJ)
        const plateInput = document.getElementById('vehicle_plate') || document.querySelector('input[name="vehicle_plate"]');
        if (plateInput) {
            function formatPlate(val) {
                if (!val) return '';
                var clean = val.replace(/[^a-zA-Z0-9]/g, '').toUpperCase();
                var m = clean.match(/^([A-Z]{1,2})(\d{1,4})([A-Z]{0,3})(.*)$/);
                if (m) {
                    var res = m[1] + ' ' + m[2];
                    if (m[3]) res += ' ' + m[3];
                    if (m[4]) res += ' ' + m[4];
                    return res;
                }
                var m2 = clean.match(/^([A-Z]{1,2})(\d{1,4})$/);
                if (m2) {
                    return m2[1] + ' ' + m2[2];
                }
                return clean;
            }

            plateInput.addEventListener('input', function () {
                var cursor = this.selectionEnd;
                var oldLen = this.value.length;
                var formatted = formatPlate(this.value);
                if (this.value !== formatted) {
                    this.value = formatted;
                    var diff = formatted.length - oldLen;
                    var newPos = Math.max(0, cursor + diff);
                    this.setSelectionRange(newPos, newPos);
                }
            });

            plateInput.addEventListener('blur', function () {
                this.value = formatPlate(this.value).trim();
            });

            if (plateInput.value) {
                plateInput.value = formatPlate(plateInput.value);
            }
        }

        // Inisialisasi awal saat halaman dibuka
        if (poInput && poInput.value.trim()) {
            handlePoChange();
        } else {
            applyMaterialMode(false);
        }
        updateBatchBadges();
        // Sinkronisasi awal Qty Surat Jalan & Qty Batch
        if (docTotalInput && docTotalInput.value) {
            syncBatchesFromDocTotal();
        } else if (container) {
            syncDocTotalFromBatches();
        }

        updateSummary();
    });
