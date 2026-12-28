const form = document.getElementById("login-form");
const errorBox = document.getElementById("login-error");
const submit = document.getElementById("login-submit");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  submit.disabled = true;
  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("password").value }),
    });
    if (response.ok) {
      window.location.replace("/");
      return;
    }
    let message = "Could not sign in. Try again.";
    try {
      const body = await response.json();
      if (typeof body.detail === "string") message = body.detail;
    } catch {
      /* keep the fallback */
    }
    errorBox.textContent = message;
  } catch {
    errorBox.textContent = "Could not reach CallProof. Check that the server is running.";
  }
  errorBox.hidden = false;
  submit.disabled = false;
  document.getElementById("password").select();
});

document.getElementById("toggle-password").addEventListener("click", (event) => {
  const input = document.getElementById("password");
  const show = input.type === "password";
  input.type = show ? "text" : "password";
  event.currentTarget.textContent = show ? "Hide" : "Show";
  event.currentTarget.setAttribute("aria-label", show ? "Hide password" : "Show password");
  event.currentTarget.setAttribute("aria-pressed", String(show));
});
