document.querySelectorAll("[data-seat-form]").forEach((form) => {
    const summary = form.querySelector("[data-seat-summary]");
    if (!summary) {
        return;
    }

    form.addEventListener("change", (event) => {
        const seat = event.target.closest('input[name="seat_number"]');
        if (seat && seat.checked) {
            summary.textContent = `Seat ${seat.value} selected`;
            summary.classList.add("has-selection");
        }
    });

    const selectedSeat = form.querySelector('input[name="seat_number"]:checked');
    if (selectedSeat) {
        summary.textContent = `Seat ${selectedSeat.value} selected`;
        summary.classList.add("has-selection");
    }
});
