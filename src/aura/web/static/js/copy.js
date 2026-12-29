/* Kopiointipainike: <button data-copy="elementin-id" data-copied="Kopioitu" hidden>.
 *
 * Painike on piilossa, kunnes selain tukee leikepöytää (vain https ja
 * localhost). Ilman tukea osoitteen voi silti valita ja kopioida käsin.
 */
document.querySelectorAll("[data-copy]").forEach((button) => {
    if (!navigator.clipboard) return;
    const source = document.getElementById(button.dataset.copy);
    const status = button.parentElement.querySelector("[role=status]");
    const label = button.textContent;
    let timer;
    button.hidden = false;
    button.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(source.textContent.trim());
        } catch {
            // Lupa evätty: valitaan osoite, jotta sen voi kopioida käsin.
            window.getSelection().selectAllChildren(source);
            return;
        }
        button.textContent = button.dataset.copied;
        status.textContent = button.dataset.copied;
        clearTimeout(timer);
        timer = setTimeout(() => {
            button.textContent = label;
            status.textContent = "";
        }, 2000);
    });
});
