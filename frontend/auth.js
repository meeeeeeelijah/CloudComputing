// These routes must be implemented by your backend.
// If the API is on another host, replace this with its full HTTPS URL.
const AUTH_API = "https://diet-analysis-func-6q470d.azurewebsites.net/api/auth";

const authView = document.getElementById("authView");
const dashboardView = document.getElementById("dashboardView");
const userMenu = document.getElementById("userMenu");
const authMessage = document.getElementById("authMessage");
const loginForm = document.getElementById("loginForm");
const registerForm = document.getElementById("registerForm");
const authTitle = document.getElementById("authTitle");
const toggleAuthMode = document.getElementById("toggleAuthMode");

function showAuth(message = "") {
    authView.hidden = false;
    dashboardView.hidden = true;
    userMenu.hidden = true;
    authMessage.textContent = message;
}

function showDashboard(user) {
    authView.hidden = true;
    dashboardView.hidden = false;
    userMenu.hidden = false;
    document.getElementById("loggedInUser").textContent =
        user.name || user.email || "Signed in";

    document.dispatchEvent(new Event("auth:ready"));
}

async function authRequest(path, options = {}) {
    const response = await fetch(`${AUTH_API}${path}`, {
        credentials: "include",
        ...options
    });

    const text = await response.text();
    let data = {};

    if (text) {
        try {
            data = JSON.parse(text);
        } catch {
            data = { message: text };
        }
    }

    if (!response.ok) {
        throw new Error(data.message || `Request failed (${response.status})`);
    }

    return data;
}

function setAuthMode(mode) {
    const registering = mode === "register";
    loginForm.hidden = registering;
    registerForm.hidden = !registering;
    authTitle.textContent = registering ? "Create an account" : "Log in to Nutritional Insights";
    toggleAuthMode.textContent = registering
        ? "Already have an account? Log in"
        : "Need an account? Register";
    authMessage.textContent = "";
}

toggleAuthMode.addEventListener("click", () => {
    setAuthMode(registerForm.hidden ? "register" : "login");
});

loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    authMessage.textContent = "Logging in...";

    try {
        const data = await authRequest("/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                email: document.getElementById("loginEmail").value,
                password: document.getElementById("loginPassword").value
            })
        });

        showDashboard(data.user);
    } catch (error) {
        authMessage.textContent = error.message;
    }
});

registerForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    authMessage.textContent = "Creating your account...";

    try {
        const data = await authRequest("/register", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                name: document.getElementById("registerName").value,
                email: document.getElementById("registerEmail").value,
                password: document.getElementById("registerPassword").value
            })
        });

        showDashboard(data.user);
    } catch (error) {
        authMessage.textContent = error.message;
    }
});

document.querySelectorAll("[data-provider]").forEach((button) => {
    button.addEventListener("click", () => {
        const provider = button.dataset.provider;
        window.location.assign(`${AUTH_API}/${provider}`);
    });
});

document.getElementById("logoutButton").addEventListener("click", async () => {
    try {
        await authRequest("/logout", { method: "POST" });
        showAuth();
    } catch (error) {
        showAuth(`Could not log out: ${error.message}`);
    }
});

async function checkSession() {
    try {
        const data = await authRequest("/me");
        showDashboard(data.user);
    } catch (error) {
        showAuth(error.message.includes("(401)") ? "" : error.message);
    }
}

checkSession();