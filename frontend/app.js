// Azure Function that returns the diet summary used by the charts and table.
const API_ENDPOINT =
  "https://diet-analysis-func-6q470d.azurewebsites.net/api/process-diet-data";

// Assumes the recipe endpoint is hosted by the same Function App.
const RECIPES_ENDPOINT = new URL("/api/recipes", API_ENDPOINT).toString();

const RECIPE_PAGE_SIZE = 10;

let allResults = {};
let filteredResults = {};
let recipePage = 1;
let recipeTotalPages = 1;
let recipeSearchTimer;

let barChart;
let lineChart;
let pieChart;

const statusMessage = document.getElementById("statusMessage");
const resultsTable = document.getElementById("resultsTable");
const searchInput = document.getElementById("searchInput");
const dietFilter = document.getElementById("dietFilter");
const recipeStatus = document.getElementById("recipeStatus");
const recipeResults = document.getElementById("recipeResults");

function setStatus(message, type = "") {
  statusMessage.textContent = message;
  statusMessage.className = `status-message ${type}`;
}

function formatDietName(diet) {
  const name = String(diet || "");
  return name ? name.charAt(0).toUpperCase() + name.slice(1) : "";
}

function normalizeApiData(data) {
  const source = data.results || data.data || data;

  if (!source || typeof source !== "object" || Array.isArray(source)) {
    throw new Error("The dashboard API returned an invalid response.");
  }

  return source;
}

async function loadDashboardData() {
  const startTime = performance.now();
  setStatus("Loading data from the Azure Function...");

  try {
    const response = await fetch(API_ENDPOINT, {
      credentials: "include"
    });

    if (!response.ok) {
      throw new Error(`Request failed with status ${response.status}`);
    }

    const data = normalizeApiData(await response.json());
    allResults = data;
    filteredResults = { ...allResults };

    document.getElementById("executionTime").textContent =
      `${Math.round(performance.now() - startTime)} ms`;

    populateDietFilter();
    renderDashboard();
    setStatus("Data loaded successfully from Azure.", "success");
  } catch (error) {
    console.error("Unable to load dashboard data:", error);
    setStatus(`Unable to load dashboard data: ${error.message}`, "error");
  }
}

function populateDietFilter() {
  const previousSelection = dietFilter.value;
  const diets = Object.keys(allResults).sort();

  dietFilter.replaceChildren();

  const allOption = document.createElement("option");
  allOption.value = "all";
  allOption.textContent = "All Diet Types";
  dietFilter.appendChild(allOption);

  diets.forEach((diet) => {
    const option = document.createElement("option");
    option.value = diet;
    option.textContent = formatDietName(diet);
    dietFilter.appendChild(option);
  });

  dietFilter.value = diets.includes(previousSelection) ? previousSelection : "all";
}

function applyFilters() {
  const selectedDiet = dietFilter.value;

  filteredResults = Object.fromEntries(
    Object.entries(allResults).filter(
      ([diet]) => selectedDiet === "all" || selectedDiet === diet
    )
  );

  renderDashboard();
}

function clearFilters() {
  searchInput.value = "";
  dietFilter.value = "all";
  recipePage = 1;
  filteredResults = { ...allResults };

  renderDashboard();
  loadRecipes();
}

function renderDashboard() {
  const diets = Object.keys(filteredResults);
  const values = Object.values(filteredResults);

  updateMetadata(values);
  updateTable(diets, values);
  updateCharts(diets, values);
}

function updateMetadata(values) {
  const totalRecipes = values.reduce(
    (total, item) => total + Number(item.recipe_count || 0),
    0
  );

  document.getElementById("dietCount").textContent = String(values.length);
  document.getElementById("recipeCount").textContent =
    totalRecipes.toLocaleString();
}

function updateTable(diets, values) {
  resultsTable.replaceChildren();

  if (values.length === 0) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.textContent = "No matching diet types found.";
    row.appendChild(cell);
    resultsTable.appendChild(row);
    return;
  }

  diets.forEach((diet, index) => {
    const item = values[index];
    const row = document.createElement("tr");

    [
      formatDietName(diet),
      Number(item.average_protein_g || 0).toFixed(2),
      Number(item.average_carbs_g || 0).toFixed(2),
      Number(item.average_fat_g || 0).toFixed(2),
      Number(item.recipe_count || 0).toLocaleString()
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.appendChild(cell);
    });

    resultsTable.appendChild(row);
  });
}

function destroyCharts() {
  [barChart, lineChart, pieChart].forEach((chart) => {
    if (chart) {
      chart.destroy();
    }
  });
}

function updateCharts(diets, values) {
  destroyCharts();

  const labels = diets.map(formatDietName);
  const chartColors = ["#64a0f4", "#13b981", "#c77df1", "#ff9f43", "#ff6b81"];

  const commonOptions = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: {
        labels: {
          color: "#eeeeee"
        }
      }
    },
    scales: {
      x: {
        ticks: { color: "#b8c2d0" },
        grid: { color: "#292d35" }
      },
      y: {
        ticks: { color: "#b8c2d0" },
        grid: { color: "#292d35" }
      }
    }
  };

  barChart = new Chart(document.getElementById("barChart"), {
    type: "bar",
    data: {
      labels,
      datasets: [
        {
          label: "Protein (g)",
          data: values.map((item) => Number(item.average_protein_g || 0)),
          backgroundColor: "#64a0f4"
        },
        {
          label: "Carbs (g)",
          data: values.map((item) => Number(item.average_carbs_g || 0)),
          backgroundColor: "#13b981"
        },
        {
          label: "Fat (g)",
          data: values.map((item) => Number(item.average_fat_g || 0)),
          backgroundColor: "#c77df1"
        }
      ]
    },
    options: commonOptions
  });

  lineChart = new Chart(document.getElementById("lineChart"), {
    type: "line",
    data: {
      labels,
      datasets: [
        {
          label: "Recipe Count",
          data: values.map((item) => Number(item.recipe_count || 0)),
          borderColor: "#4dd0e1",
          backgroundColor: "rgba(77, 208, 225, 0.2)",
          pointBackgroundColor: "#4dd0e1",
          pointRadius: 5,
          fill: true,
          tension: 0.35
        }
      ]
    },
    options: commonOptions
  });

  pieChart = new Chart(document.getElementById("pieChart"), {
    type: "pie",
    data: {
      labels,
      datasets: [
        {
          label: "Recipe Distribution",
          data: values.map((item) => Number(item.recipe_count || 0)),
          backgroundColor: chartColors
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          labels: {
            color: "#eeeeee"
          }
        }
      }
    }
  });
}

async function loadRecipes() {
  const params = new URLSearchParams({
    q: searchInput.value.trim(),
    diet: dietFilter.value,
    page: String(recipePage),
    pageSize: String(RECIPE_PAGE_SIZE)
  });

  recipeStatus.textContent = "Loading recipes...";
  recipeResults.replaceChildren();

  try {
    const response = await fetch(`${RECIPES_ENDPOINT}?${params}`, {
      credentials: "include"
    });

    if (!response.ok) {
      throw new Error(`Request failed with status ${response.status}`);
    }

    const data = await response.json();

    // Expected API response: { items: [...], page: 1, totalPages: 4 }
    if (!data || !Array.isArray(data.items)) {
      throw new Error("The recipe API response must contain an items array.");
    }

    recipeTotalPages = Math.max(1, Number(data.totalPages) || 1);
    recipePage = Math.min(recipePage, recipeTotalPages);

    data.items.forEach((recipe) => {
      const row = document.createElement("tr");
      const details = recipe.description || recipe.ingredients || "";

      [
        recipe.name || recipe.title || "",
        recipe.diet_type || recipe.diet || "",
        Array.isArray(details) ? details.join(", ") : String(details)
      ].forEach((value) => {
        const cell = document.createElement("td");
        cell.textContent = String(value);
        row.appendChild(cell);
      });

      recipeResults.appendChild(row);
    });

    document.getElementById("pageStatus").textContent =
      `Page ${recipePage} of ${recipeTotalPages}`;
    document.getElementById("previousPage").disabled = recipePage <= 1;
    document.getElementById("nextPage").disabled =
      recipePage >= recipeTotalPages;

    recipeStatus.textContent = data.items.length
      ? `Showing ${data.items.length} recipes.`
      : "No recipes matched your search.";
  } catch (error) {
    console.error("Unable to load recipes:", error);
    recipeStatus.textContent = `Unable to load recipes: ${error.message}`;
    document.getElementById("pageStatus").textContent = `Page ${recipePage}`;
    document.getElementById("previousPage").disabled = recipePage <= 1;
    document.getElementById("nextPage").disabled = true;
  }
}

document
  .getElementById("refreshButton")
  .addEventListener("click", loadDashboardData);

document
  .getElementById("applyFilterButton")
  .addEventListener("click", () => {
    recipePage = 1;
    applyFilters();
    loadRecipes();
  });

document
  .getElementById("clearFilterButton")
  .addEventListener("click", clearFilters);

searchInput.addEventListener("input", () => {
  recipePage = 1;
  clearTimeout(recipeSearchTimer);
  recipeSearchTimer = setTimeout(loadRecipes, 300);
});

dietFilter.addEventListener("change", () => {
  recipePage = 1;
  applyFilters();
  loadRecipes();
});

document.getElementById("previousPage").addEventListener("click", () => {
  if (recipePage > 1) {
    recipePage -= 1;
    loadRecipes();
  }
});

document.getElementById("nextPage").addEventListener("click", () => {
  if (recipePage < recipeTotalPages) {
    recipePage += 1;
    loadRecipes();
  }
});

// auth.js should dispatch this event after confirming a valid login/session.
document.addEventListener("auth:ready", () => {
  loadDashboardData();
  loadRecipes();
});