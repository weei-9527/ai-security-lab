const addCase = document.getElementById("add-case");
if (addCase) {
  addCase.addEventListener("click", () => {
    const template = document.getElementById("case-template");
    const newCase = template.content.cloneNode(true);
    const firstInput = newCase.querySelector("input");
    document.getElementById("plan-cases").append(newCase);
    firstInput.focus();
  });
}
