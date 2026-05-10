document.addEventListener("DOMContentLoaded", () => {
  const toggleBtn = document.getElementById("chatbot-toggle");
  const closeBtn = document.getElementById("chatbot-close");
  const hint = document.getElementById("chatbot-hint");
  const panel = document.getElementById("chatbot-panel");
  const chatForm = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const messages = document.getElementById("chat-messages");
  const quickActionsWrap = document.querySelector(".chat-quick-actions");
  const currentProductId = document.body?.dataset?.currentProductId || null;
  const history = [];

  function escapeHtml(text = "") {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/\"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function stableHash(text = "") {
    let hash = 0;
    const source = String(text || "product");
    for (let index = 0; index < source.length; index += 1) {
      hash = ((hash << 5) - hash) + source.charCodeAt(index);
      hash |= 0;
    }
    return Math.abs(hash);
  }

  function productImageKeywords(name = "", category = "") {
    const text = `${name} ${category}`.toLowerCase();
    const checks = [
      [["iphone", "smartphone", "mobile", "phone"], "iphone,smartphone,product"],
      [["laptop", "macbook", "notebook"], "laptop,computer,product"],
      [["mouse"], "computer mouse,wireless mouse,product"],
      [["earbuds", "headphones", "speaker"], "earbuds,headphones,product"],
      [["watch"], "watch,product"],
      [["shoe", "sneaker", "footwear", "trainer"], "sneakers,shoes,product"],
      [["lipstick", "cosmetic", "makeup"], "lipstick,cosmetics,product"],
      [["serum", "sunscreen", "cleanser", "moisturizer", "skin"], "skincare,cosmetics,product"],
      [["jeans", "denim"], "jeans,fashion,product"],
      [["dress"], "dress,fashion,product"],
      [["shirt", "t-shirt", "top", "hoodie", "jacket", "kurta", "trousers", "cardigan", "co-ord"], "fashion clothing,apparel,product"],
      [["bag", "wallet", "belt", "accessories"], "handbag,accessories,product"],
      [["grocery", "snack", "oats", "rice", "tea", "coffee", "honey"], "grocery,packaged food,product"],
      [["home", "living", "lamp", "decor", "bedding", "kitchen"], "home decor,interior,product"],
      [["sports", "yoga", "fitness", "training"], "sports gear,fitness,product"],
      [["kids", "children"], "kids clothing,children fashion,product"]
    ];
    const found = checks.find(([tokens]) => tokens.some((token) => text.includes(token)));
    if (found) return found[1];
    if (text.includes("electronics")) return "electronics gadget,product";
    if (text.includes("fashion")) return "fashion clothing,product";
    return `${category || "retail"} product ecommerce`;
  }

  function fallbackProductImage(name = "", category = "", id = "") {
    const text = `${name} ${category}`.toLowerCase();
    const fallbackSets = {
      phone: [
        "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1598327105666-5b89351aff97?q=80&w=900&auto=format&fit=crop"
      ],
      laptop: [
        "https://images.unsplash.com/photo-1496181133206-80ce9b88a853?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?q=80&w=900&auto=format&fit=crop"
      ],
      beauty: [
        "https://images.unsplash.com/photo-1596462502278-27bfdc403348?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1522338242992-e1a54906a8da?q=80&w=900&auto=format&fit=crop"
      ],
      footwear: [
        "https://images.unsplash.com/photo-1542291026-7eec264c27ff?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1549298916-b41d501d3772?q=80&w=900&auto=format&fit=crop"
      ],
      fashion: [
        "https://images.unsplash.com/photo-1529139574466-a303027c1d8b?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1515886657613-9f3515b0c78f?q=80&w=900&auto=format&fit=crop"
      ],
      electronics: [
        "https://images.unsplash.com/photo-1516321318423-f06f85e504b3?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1587829741301-dc798b83add3?q=80&w=900&auto=format&fit=crop"
      ],
      home: [
        "https://images.unsplash.com/photo-1513161455079-7dc1de15ef3e?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1505693416388-ac5ce068fe85?q=80&w=900&auto=format&fit=crop"
      ],
      grocery: [
        "https://images.unsplash.com/photo-1542838132-92c53300491e?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1608686207856-001b95cf60ca?q=80&w=900&auto=format&fit=crop"
      ],
      sports: [
        "https://images.unsplash.com/photo-1517649763962-0c623066013b?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1518611012118-696072aa579a?q=80&w=900&auto=format&fit=crop"
      ],
      accessories: [
        "https://images.unsplash.com/photo-1515562141207-7a88fb7ce338?q=80&w=900&auto=format&fit=crop",
        "https://images.unsplash.com/photo-1584917865442-de89df76afd3?q=80&w=900&auto=format&fit=crop"
      ]
    };
    let group = "fashion";
    if (text.includes("iphone") || text.includes("phone") || text.includes("mobile")) group = "phone";
    else if (text.includes("laptop") || text.includes("macbook")) group = "laptop";
    else if (text.includes("lipstick") || text.includes("serum") || text.includes("skin") || text.includes("cosmetic")) group = "beauty";
    else if (text.includes("shoe") || text.includes("sneaker") || text.includes("footwear")) group = "footwear";
    else if (text.includes("electronics") || text.includes("mouse") || text.includes("earbuds")) group = "electronics";
    else if (text.includes("home") || text.includes("living") || text.includes("decor")) group = "home";
    else if (text.includes("grocery") || text.includes("snack") || text.includes("oats")) group = "grocery";
    else if (text.includes("sports") || text.includes("fitness")) group = "sports";
    else if (text.includes("watch") || text.includes("bag") || text.includes("accessor")) group = "accessories";
    const images = fallbackSets[group] || fallbackSets.fashion;
    return images[stableHash(`${name}-${category}-${id}`) % images.length];
  }

  function buildSmartProductImageUrl(name = "", category = "", id = "", width = 900, height = 1100) {
    const keywords = productImageKeywords(name, category);
    const encodedKeywords = encodeURIComponent(keywords).replace(/%2C/g, ",");
    const lock = 1000 + (stableHash(`${id}-${name}-${category}`) % 899000);
    return `https://loremflickr.com/${width}/${height}/${encodedKeywords}?lock=${lock}`;
  }

  function isStoredProductImageUrl(value = "") {
    const source = String(value || "");
    return source.includes("/uploads/") || source.includes("/static/images/");
  }

  function applySmartImages(root = document) {
    root.querySelectorAll?.("[data-smart-image]").forEach((image) => {
      const productName = image.dataset.productName || image.alt || "";
      const category = image.dataset.productCategory || "";
      const id = image.dataset.productId || productName;
      const stored = image.dataset.uploadedImage === "1" || isStoredProductImageUrl(image.getAttribute("src"));
      const fallback = fallbackProductImage(productName, category, id);

      image.onerror = () => {
        if (stored) return;
        if (image.dataset.fallbackApplied === "1") return;
        image.dataset.fallbackApplied = "1";
        image.src = fallback;
      };

      if (stored || image.dataset.smartApplied === "1") return;
      image.dataset.smartApplied = "1";
      image.src = buildSmartProductImageUrl(productName, category, id);
    });
  }

  window.applySmartProductImages = applySmartImages;

  function formatBotText(text = "") {
    const safe = escapeHtml(text);
    const lines = safe.split("\n").filter(Boolean);

    if (lines.length <= 1) {
      return `<div class="msg-text">${safe}</div>`;
    }

    const first = lines.shift();
    const listItems = lines.map((line) => `<li>${line.replace(/^-\s*/, "")}</li>`).join("");
    return `
      <div class="msg-text">${first}</div>
      <ul class="msg-list">${listItems}</ul>
    `;
  }

  function renderProductCards(products = []) {
    if (!products.length) return "";

    return `
      <div class="chat-product-grid">
        ${products.slice(0, 4).map((product) => `
          <a class="chat-product-card" href="${escapeHtml(product.url || `/product/${product.id}`)}">
            <img src="${escapeHtml(product.image || "")}" alt="${escapeHtml(product.name || "Product")}" loading="lazy" data-smart-image data-product-id="${escapeHtml(product.id || product.name || "")}" data-product-name="${escapeHtml(product.name || "")}" data-product-category="${escapeHtml(product.category || "")}" data-uploaded-image="${product.image_url || product.image_blob_name ? "1" : "0"}" />
            <span class="chat-product-copy">
              <strong>${escapeHtml(product.name || "")}</strong>
              <small>${escapeHtml(product.category || "")} | &#8377;${Number(product.price || 0).toFixed(0)}</small>
              <small>${Number(product.rating || 0).toFixed(1)}/5 | ${Number(product.stock || 0)} in stock</small>
            </span>
          </a>
        `).join("")}
      </div>
    `;
  }

  function addMessage(text, cls, options = {}) {
    if (!messages) return;
    const div = document.createElement("div");
    div.className = cls;

    if (cls.includes("bot")) {
      div.innerHTML = formatBotText(text) + renderProductCards(options.products || []);
      applySmartImages(div);
    } else {
      div.innerHTML = `<div class="msg-text">${escapeHtml(text)}</div>`;
    }

    messages.appendChild(div);
    messages.scrollTop = messages.scrollHeight;
    history.push({ role: cls.includes("user") ? "user" : "assistant", content: text });
    if (history.length > 12) history.shift();
  }

  function addTyping() {
    if (!messages) return;
    removeTyping();
    const div = document.createElement("div");
    div.className = "bot-msg typing-msg";
    div.id = "typing-msg";
    div.innerHTML = '<div class="typing-dots"><span></span><span></span><span></span></div>';
    messages.appendChild(div);
    messages.scrollTop = messages.scrollHeight;
  }

  function removeTyping() {
    const typing = document.getElementById("typing-msg");
    if (typing) typing.remove();
  }

  function openChat() {
    if (panel) panel.classList.remove("hidden");
    document.body.classList.add("chatbot-open");
    if (hint) hint.classList.add("hidden");
    if (input) input.focus();
  }

  function closeChat() {
    if (panel) panel.classList.add("hidden");
    document.body.classList.remove("chatbot-open");
  }

  function renderQuickActions(actions = []) {
    if (!quickActionsWrap) return;
    quickActionsWrap.innerHTML = "";

    actions.forEach((action) => {
      const btn = document.createElement("button");
      btn.className = "chip-btn";
      btn.type = "button";
      btn.textContent = action.label || "Ask";

      if (action.chat) {
        btn.addEventListener("click", () => {
          openChat();
          sendMessage(action.chat);
        });
      } else if (action.ticket) {
        btn.addEventListener("click", () => {
          openChat();
          raiseTicket(action.ticket);
        });
      }

      quickActionsWrap.appendChild(btn);
    });
  }

  async function sendMessage(prefilledText = null) {
    const text = prefilledText || input?.value?.trim();
    if (!text) return;

    addMessage(text, "user-msg");
    if (input) input.value = "";
    addTyping();

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message: text,
          current_product_id: currentProductId,
          history
        })
      });

      const data = await response.json().catch(() => ({}));
      removeTyping();
      addMessage(data.response || "Sorry, I could not process that.", "bot-msg", { products: data.products || [] });
      renderQuickActions(data.quick_actions || []);
    } catch (e) {
      removeTyping();
      addMessage("Sorry, something went wrong. Please try again.", "bot-msg");
    }
  }

  async function raiseTicket(message) {
    addMessage(message, "user-msg");
    addTyping();

    try {
      const response = await fetch("/api/raise-ticket", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          message,
          current_product_id: currentProductId,
          history
        })
      });

      const data = await response.json().catch(() => ({}));
      removeTyping();
      addMessage(data.response || "Your request has been submitted.", "bot-msg");
      renderQuickActions(data.quick_actions || []);
    } catch (e) {
      removeTyping();
      addMessage("Unable to raise a ticket right now.", "bot-msg");
    }
  }

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      if (panel?.classList.contains("hidden")) {
        openChat();
      } else {
        closeChat();
      }
    });
  }

  if (closeBtn) {
    closeBtn.addEventListener("click", closeChat);
  }

  if (chatForm) {
    chatForm.addEventListener("submit", (e) => {
      e.preventDefault();
      sendMessage();
    });
  }

  renderQuickActions([
    { label: "Trending", chat: "Recommend trending products" },
    { label: "Best ratings", chat: "Which products have best ratings?" },
    { label: "Offers", chat: "What are today's offers?" },
    { label: "Track order", chat: "Help me track my order" }
  ]);

  window.setTimeout(() => {
    if (hint && panel?.classList.contains("hidden")) {
      hint.classList.remove("hidden");
    }
  }, 1200);

  const categoryToggle = document.querySelector("[data-category-toggle]");
  const categoryWrap = categoryToggle?.closest(".nav-category-wrap");
  const mobileNavToggle = document.querySelector("[data-mobile-nav-toggle]");
  const customerNav = document.querySelector("[data-customer-nav]");

  if (categoryToggle && categoryWrap) {
    categoryToggle.addEventListener("click", (event) => {
      event.stopPropagation();
      const isOpen = categoryWrap.classList.toggle("open");
      categoryToggle.setAttribute("aria-expanded", String(isOpen));
    });
  }

  if (mobileNavToggle && customerNav) {
    mobileNavToggle.addEventListener("click", () => {
      customerNav.classList.toggle("open");
      document.body.classList.toggle("nav-open", customerNav.classList.contains("open"));
    });
  }

  document.addEventListener("click", (event) => {
    if (categoryWrap && !categoryWrap.contains(event.target)) {
      categoryWrap.classList.remove("open");
      categoryToggle?.setAttribute("aria-expanded", "false");
    }
  });

  function renderSearchSuggestions(wrap, products = [], query = "") {
    if (!wrap) return;

    if (!products.length) {
      wrap.innerHTML = `
        <div class="suggestion-empty">
          No product matches yet for "${escapeHtml(query)}"
        </div>
      `;
      wrap.classList.remove("hidden");
      return;
    }

    wrap.innerHTML = products.map((product) => `
      <a class="suggestion-item" href="/product/${product.id}">
        <img src="${escapeHtml(product.image || "")}" alt="${escapeHtml(product.name || "Product")}" data-smart-image data-product-id="${escapeHtml(product.id || product.name || "")}" data-product-name="${escapeHtml(product.name || "")}" data-product-category="${escapeHtml(product.category || "")}" data-uploaded-image="${product.image_url || product.image_blob_name ? "1" : "0"}" />
        <span>
          <strong>${escapeHtml(product.name || "")}</strong>
          <small>${escapeHtml(product.category || "")} | &#8377;${Number(product.price || 0).toFixed(0)}</small>
        </span>
      </a>
    `).join("") + `
      <a class="suggestion-view-all" href="/products?q=${encodeURIComponent(query)}">View all results</a>
    `;
    wrap.classList.remove("hidden");
    applySmartImages(wrap);
  }

  function initSearchForm(form) {
    const searchInput = form.querySelector("[data-search-input]");
    const suggestions = form.querySelector("[data-search-suggestions]");
    let timer = null;

    if (!searchInput || !suggestions) return;

    searchInput.addEventListener("input", () => {
      const query = searchInput.value.trim();
      window.clearTimeout(timer);

      if (query.length < 2) {
        suggestions.classList.add("hidden");
        suggestions.innerHTML = "";
        return;
      }

      timer = window.setTimeout(async () => {
        try {
          const response = await fetch("/api/search", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ query, n_results: 7 })
          });
          const data = await response.json().catch(() => ({ products: [] }));
          renderSearchSuggestions(suggestions, data.products || [], query);
        } catch (error) {
          suggestions.innerHTML = '<div class="suggestion-empty">Search is unavailable right now.</div>';
          suggestions.classList.remove("hidden");
        }
      }, 140);
    });

    searchInput.addEventListener("focus", () => {
      if (suggestions.innerHTML.trim()) {
        suggestions.classList.remove("hidden");
      }
    });

    form.addEventListener("submit", () => {
      suggestions.classList.add("hidden");
    });
  }

  document.querySelectorAll("[data-search-form]").forEach(initSearchForm);

  document.addEventListener("click", (event) => {
    document.querySelectorAll("[data-search-form]").forEach((form) => {
      if (!form.contains(event.target)) {
        form.querySelector("[data-search-suggestions]")?.classList.add("hidden");
      }
    });
  });

  function initProductSorting() {
    const grid = document.querySelector("[data-sortable-grid]");
    if (!grid) return;
    const buttons = Array.from(document.querySelectorAll("[data-sort-products]"));
    const original = Array.from(grid.children);

    function sortGrid(mode) {
      const items = Array.from(grid.children);
      const sorted = mode === "featured"
        ? original
        : items.sort((a, b) => {
            const aPrice = Number(a.dataset.price || 0);
            const bPrice = Number(b.dataset.price || 0);
            const aRating = Number(a.dataset.rating || 0);
            const bRating = Number(b.dataset.rating || 0);
            if (mode === "price-low") return aPrice - bPrice;
            if (mode === "price-high") return bPrice - aPrice;
            if (mode === "rating") return bRating - aRating;
            return 0;
          });
      sorted.forEach((item) => grid.appendChild(item));
      buttons.forEach((button) => button.classList.toggle("active", button.dataset.sortProducts === mode));
    }

    buttons.forEach((button) => {
      button.addEventListener("click", () => sortGrid(button.dataset.sortProducts || "featured"));
    });
    buttons[0]?.classList.add("active");
  }

  function initProductGallery() {
    const mainImage = document.querySelector(".product-gallery-main img");
    const thumbs = document.querySelectorAll(".product-thumbnail-row button");
    if (!mainImage || !thumbs.length) return;

    thumbs.forEach((button) => {
      button.addEventListener("click", () => {
        const img = button.querySelector("img");
        if (!img) return;
        mainImage.src = img.src;
        mainImage.alt = img.alt || mainImage.alt;
        thumbs.forEach((item) => item.classList.remove("active"));
        button.classList.add("active");
      });
    });
  }

  function productCardHtml(product) {
    const uploaded = product.uploaded || isStoredProductImageUrl(product.image);
    return `
      <article class="product-card recent-card">
        <a class="product-image-link" href="/product/${encodeURIComponent(product.id)}">
          <img src="${escapeHtml(product.image || "")}" alt="${escapeHtml(product.name || "Product")}" loading="lazy" data-smart-image data-product-id="${escapeHtml(product.id || product.name || "")}" data-product-name="${escapeHtml(product.name || "")}" data-product-category="${escapeHtml(product.category || "")}" data-uploaded-image="${uploaded ? "1" : "0"}" />
        </a>
        <div class="product-info">
          <span class="category">${escapeHtml(product.category || "Product")}</span>
          <h3><a href="/product/${encodeURIComponent(product.id)}">${escapeHtml(product.name || "Product")}</a></h3>
          <div class="price-stack"><strong>&#8377;${Number(product.price || 0).toFixed(0)}</strong></div>
          <a class="btn btn-small btn-outline" href="/product/${encodeURIComponent(product.id)}">View Again</a>
        </div>
      </article>
    `;
  }

  function initRecentlyViewed() {
    const storageKey = "shopnova_recently_viewed";
    const current = document.querySelector("[data-recent-product]");
    let recent = [];
    try {
      recent = JSON.parse(localStorage.getItem(storageKey) || "[]");
    } catch (error) {
      recent = [];
    }

    if (current) {
      const product = {
        id: current.dataset.productId,
        name: current.dataset.productName,
        category: current.dataset.productCategory,
        price: current.dataset.productPrice,
        image: current.dataset.productImage,
        uploaded: current.dataset.productUploaded === "1" || isStoredProductImageUrl(current.dataset.productImage)
      };
      if (!product.uploaded) {
        product.image = buildSmartProductImageUrl(product.name, product.category, product.id);
      }
      recent = [product, ...recent.filter((item) => String(item.id) !== String(product.id))].slice(0, 8);
      localStorage.setItem(storageKey, JSON.stringify(recent));
    }

    document.querySelectorAll("[data-recently-viewed]").forEach((grid) => {
      const visible = recent.filter((item) => !current || String(item.id) !== String(current.dataset.productId)).slice(0, 4);
      const section = grid.closest(".recently-viewed-section");
      if (!visible.length) {
        if (section) section.style.display = "none";
        return;
      }
      grid.innerHTML = visible.map(productCardHtml).join("");
      applySmartImages(grid);
    });
  }

  function initAddToCartFeedback() {
    document.querySelectorAll('form[action^="/cart/add/"]').forEach((form) => {
      form.addEventListener("submit", () => {
        const button = form.querySelector("button");
        if (!button) return;
        button.classList.add("cart-adding");
        button.textContent = "Adding...";
      });
    });
  }

  function initReviewSystem() {
    const modal = document.querySelector("[data-review-modal]");
    const form = document.getElementById("review-form");
    if (!modal || !form) return;

    const orderInput = document.getElementById("review-order-id");
    const productInput = document.getElementById("review-product-id");
    const ratingInput = document.getElementById("review-rating");
    const textInput = document.getElementById("review-text");
    const productNameEl = document.querySelector("[data-review-product-name]");
    const messageEl = document.querySelector("[data-review-message]");
    const submitBtn = document.querySelector("[data-review-submit]");
    const toast = document.getElementById("review-toast");
    const stars = Array.from(document.querySelectorAll("[data-star]"));
    let activeCard = null;

    function showToast(message, state = "success") {
      if (!toast) return;
      toast.textContent = message;
      toast.className = `review-toast ${state}`;
      window.setTimeout(() => {
        toast.classList.add("hidden");
      }, 3200);
    }

    function setMessage(message = "", state = "") {
      if (!messageEl) return;
      messageEl.textContent = message;
      messageEl.className = `review-form-message ${state}`;
    }

    function setRating(value) {
      if (ratingInput) ratingInput.value = value ? String(value) : "";
      stars.forEach((star) => {
        const starValue = Number(star.dataset.star || 0);
        star.classList.toggle("active", starValue <= Number(value || 0));
      });
    }

    function openReview(button) {
      activeCard = button.closest("[data-review-card]");
      if (orderInput) orderInput.value = button.dataset.orderId || "";
      if (productInput) productInput.value = button.dataset.productId || "";
      if (productNameEl) {
        productNameEl.textContent = button.dataset.productName
          ? `Share your experience with ${button.dataset.productName}.`
          : "Share your experience with this delivered product.";
      }
      if (textInput) textInput.value = "";
      setRating("");
      setMessage("");
      modal.classList.remove("hidden");
      modal.setAttribute("aria-hidden", "false");
      window.setTimeout(() => stars[0]?.focus(), 20);
    }

    function closeReview() {
      modal.classList.add("hidden");
      modal.setAttribute("aria-hidden", "true");
      activeCard = null;
      setMessage("");
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "Submit Review";
      }
    }

    function renderSubmittedCard(review) {
      const card = activeCard || document.querySelector(
        `[data-review-card][data-order-id="${review.order_id}"][data-product-id="${review.product_id}"]`
      );
      if (!card) return;

      const sentiment = review.sentiment_label || "Neutral";
      card.classList.add("reviewed");
      card.innerHTML = `
        <div class="review-product-copy">
          <strong>${escapeHtml(review.product_name || card.dataset.productName || "Product")}</strong>
          <span>Verified delivered purchase</span>
        </div>
        <div class="review-submitted-state">
          <span class="review-state-label">Review Submitted</span>
          <span class="sentiment-pill sentiment-${escapeHtml(sentiment.toLowerCase())}">${escapeHtml(sentiment)}</span>
          <span class="submitted-rating">Rating ${Number(review.rating || 0)}/5</span>
        </div>
      `;
    }

    document.querySelectorAll("[data-review-open]").forEach((button) => {
      button.addEventListener("click", () => openReview(button));
    });

    document.querySelectorAll("[data-review-close]").forEach((button) => {
      button.addEventListener("click", closeReview);
    });

    stars.forEach((star) => {
      star.addEventListener("click", () => setRating(star.dataset.star));
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !modal.classList.contains("hidden")) {
        closeReview();
      }
    });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const rating = Number(ratingInput?.value || 0);
      const reviewText = textInput?.value?.trim() || "";

      if (!rating || rating < 1 || rating > 5) {
        setMessage("Choose a rating from 1 to 5.", "error");
        return;
      }

      if (reviewText.length < 3) {
        setMessage("Write a little more about the product.", "error");
        return;
      }

      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = "Analyzing...";
      }
      setMessage("Submitting review and analyzing sentiment...", "loading");

      try {
        const response = await fetch("/api/reviews", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            order_id: Number(orderInput?.value || 0),
            product_id: Number(productInput?.value || 0),
            rating,
            review_text: reviewText
          })
        });
        const data = await response.json().catch(() => ({}));

        if (!response.ok || !data.success) {
          throw new Error(data.error || "Unable to submit review.");
        }

        renderSubmittedCard(data.review || {});
        showToast("Review submitted. Admin sentiment analytics updated.", "success");
        closeReview();
      } catch (error) {
        setMessage(error.message || "Unable to submit review right now.", "error");
        if (submitBtn) {
          submitBtn.disabled = false;
          submitBtn.textContent = "Submit Review";
        }
      }
    });
  }

  applySmartImages(document);
  initProductSorting();
  initProductGallery();
  initRecentlyViewed();
  initAddToCartFeedback();
  initReviewSystem();
});
