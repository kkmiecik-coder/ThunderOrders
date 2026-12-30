"""
Product Routes
CRUD operations for products, categories, tags, and suppliers
"""

from flask import render_template, request, redirect, url_for, flash, jsonify, current_app, Response
from flask_login import login_required, current_user
from sqlalchemy import or_
from werkzeug.utils import secure_filename
import os
import io
import csv
import shutil
import sentry_sdk
from uuid import uuid4

from modules.products import products_bp
from modules.products.models import (
    Product, Category, Tag, Size, Supplier, ProductImage, product_tags, product_sizes,
    ProxyOrder, ProxyOrderItem,
    PolandOrder, PolandOrderItem, PolandOrderItemOrder,
    Manufacturer, ProductSeries, VariantGroup
)
from modules.products.forms import (
    ProductForm, CategoryForm, TagForm, SupplierForm,
    QuickTagForm, ProductSearchForm
)
from extensions import db
from utils.decorators import role_required
from utils.activity_logger import log_activity
from utils.timeutil import pl_day_bounds_utc, pl_input_to_utc


# ==========================================
# Products List
# ==========================================
@products_bp.route('/', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def list_products():
    """Display list of all products with search and filters"""

    # Initialize search form
    search_form = ProductSearchForm(request.args)

    # Base query
    query = Product.query

    # Apply search filter
    if search_form.search.data:
        search_term = f"%{search_form.search.data}%"
        query = query.filter(
            or_(
                Product.name.like(search_term),
                Product.sku.like(search_term),
                Product.ean.like(search_term)
            )
        )

    # Apply category filter
    if search_form.category_id.data:
        query = query.filter(Product.category_id == search_form.category_id.data)

    # Apply manufacturer filter
    if search_form.manufacturer.data:
        query = query.filter(Product.manufacturer_id == search_form.manufacturer.data)

    # Apply series filter
    if search_form.series.data:
        query = query.filter(Product.series_id == search_form.series.data)

    # Apply product type filter
    if search_form.product_type.data:
        query = query.filter(Product.product_type_id == search_form.product_type.data)

    # Apply supplier filter
    if search_form.supplier.data:
        query = query.filter(Product.supplier_id == search_form.supplier.data)

    # Apply tags filter
    if search_form.tags.data:
        for tag_id in search_form.tags.data:
            query = query.filter(Product.tags.any(Tag.id == tag_id))

    # Apply status filter
    if search_form.is_active.data != '':
        query = query.filter(Product.is_active == (search_form.is_active.data == '1'))

    # Apply stock filter
    if search_form.stock_filter.data:
        if search_form.stock_filter.data == 'in_stock':
            query = query.filter(Product.quantity > 0)
        elif search_form.stock_filter.data == 'out_of_stock':
            query = query.filter(Product.quantity == 0)
        elif search_form.stock_filter.data == 'low_stock':
            query = query.filter(Product.quantity < 10, Product.quantity > 0)

    # Sorting
    sort_by = request.args.get('sort', 'created_at')
    sort_order = request.args.get('order', 'desc')

    # Secondary sort by ID for consistent ordering when primary values are equal
    id_tiebreak = Product.id.desc() if sort_order == 'desc' else Product.id.asc()

    if sort_by == 'name':
        primary = Product.name.asc() if sort_order == 'asc' else Product.name.desc()
    elif sort_by == 'sku':
        primary = Product.sku.asc() if sort_order == 'asc' else Product.sku.desc()
    elif sort_by == 'price':
        primary = Product.sale_price.asc() if sort_order == 'asc' else Product.sale_price.desc()
    elif sort_by == 'quantity':
        primary = Product.quantity.asc() if sort_order == 'asc' else Product.quantity.desc()
    else:  # created_at (default)
        primary = Product.created_at.desc() if sort_order == 'desc' else Product.created_at.asc()

    query = query.order_by(primary, id_tiebreak)

    # Paginacja — wspólny wybór „ile na stronie" (utils/pagination.py),
    # zapamiętywany na czas sesji logowania.
    from utils.pagination import resolve_per_page, paginate_with_choice

    page = request.args.get('page', 1, type=int)
    per_page = resolve_per_page('products', default=50)

    pagination = paginate_with_choice(query, page, per_page)
    products = pagination.items

    return render_template(
        'admin/warehouse/products_list.html',
        products=products,
        pagination=pagination,
        per_page=per_page,
        search_form=search_form,
        current_sort=sort_by,
        current_order=sort_order
    )


# ==========================================
# Create Product
# ==========================================
@products_bp.route('/create', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'mod')
def create_product():
    """Create a new product"""

    form = ProductForm()

    # Check if this is an AJAX request (for modal)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.args.get('modal') == '1'

    # Initialize form with default values from settings (only on GET request)
    if request.method == 'GET':
        from modules.auth.models import Settings
        form.purchase_currency.data = Settings.get_value('warehouse_default_purchase_currency', 'PLN')
        form.margin.data = Settings.get_value('warehouse_default_margin', 30)

    if form.validate_on_submit():
        # Create new product
        product = Product(
            name=form.name.data,
            sku=form.sku.data if form.sku.data else None,
            ean=form.ean.data if form.ean.data else None,
            category_id=form.category_id.data if form.category_id.data != 0 else None,
            manufacturer_id=form.manufacturer_id.data if form.manufacturer_id.data != 0 else None,
            series_id=form.series_id.data if form.series_id.data != 0 else None,
            product_type_id=form.product_type_id.data if form.product_type_id.data != 0 else None,
            length=form.length.data,
            width=form.width.data,
            height=form.height.data,
            weight=form.weight.data,
            sale_price=form.sale_price.data,
            purchase_price=form.purchase_price.data,
            purchase_currency=form.purchase_currency.data,
            purchase_price_pln=form.purchase_price_pln.data,
            margin=form.margin.data,
            quantity=form.quantity.data,
            supplier_id=form.supplier_id.data if form.supplier_id.data != 0 and current_user.role == 'admin' else None,
            description=form.description.data,
            is_active=form.is_active.data,
            is_gratis='is_gratis' in request.form
        )

        # Calculate margin
        product.calculate_margin()

        # Add tags
        if form.tags.data:
            for tag_id in form.tags.data:
                tag = db.session.get(Tag, tag_id)
                if tag:
                    product.tags.append(tag)

        # Add sizes (on-hand products: max 1 size)
        sizes_data = form.sizes.data or []
        if product.product_type_id:
            from modules.products.models import ProductType
            pt = db.session.get(ProductType, product.product_type_id)
            if pt and pt.slug == 'on-hand' and len(sizes_data) > 1:
                sizes_data = sizes_data[:1]
        for size_id in sizes_data:
            size = db.session.get(Size, size_id)
            if size:
                product.sizes.append(size)

        try:
            db.session.add(product)
            db.session.commit()

            # Process image uploads from 10 individual slots
            from utils.image_processor import process_upload, allowed_file
            upload_folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'products')
            uploaded_count = 0

            for slot_num in range(1, 11):  # Slots 1-10
                file_key = f'product_image_{slot_num}'
                if file_key in request.files:
                    file = request.files[file_key]
                    if file and file.filename and allowed_file(file.filename):
                        try:
                            # Process upload (save original + compressed)
                            image_data = process_upload(file, upload_folder)

                            # Create ProductImage record
                            # First slot (#1) is always primary, others are not
                            is_primary = (slot_num == 1 and product.images.count() == 0)

                            product_image = ProductImage(
                                product_id=product.id,
                                filename=image_data['filename'],
                                path_original=image_data['path_original'],
                                path_compressed=image_data['path_compressed'],
                                is_primary=is_primary,
                                sort_order=slot_num  # Use slot number as sort order
                            )

                            db.session.add(product_image)
                            uploaded_count += 1

                        except Exception as e:
                            current_app.logger.error(f"Error uploading image for slot {slot_num}: {str(e)}")
                            continue

            if uploaded_count > 0:
                db.session.commit()

            # For AJAX requests (modal), return JSON response
            if is_ajax:
                message = f'Produkt "{product.name}" został utworzony pomyślnie.'
                if uploaded_count > 0:
                    message += f' Przesłano {uploaded_count} zdjęć.'

                return jsonify({
                    'success': True,
                    'message': message,
                    'product_id': product.id,
                    'redirect': url_for('products.list_products')
                })

            # For normal requests, use flash
            flash(f'Produkt "{product.name}" został utworzony pomyślnie.', 'success')
            if uploaded_count > 0:
                flash(f'Przesłano {uploaded_count} zdjęć.', 'success')
            return redirect(url_for('products.edit_product', product_id=product.id))

        except Exception as e:
            db.session.rollback()
            flash(f'Błąd podczas tworzenia produktu: {str(e)}', 'error')

            # For AJAX requests, return JSON error
            if is_ajax:
                return jsonify({
                    'success': False,
                    'error': str(e)
                }), 400

    # Get max images from settings
    from modules.auth.models import Settings
    max_images = Settings.get_value('warehouse_image_max_per_product', 10)

    # If validation failed - return modal template for AJAX requests, full page for normal requests
    template = 'admin/warehouse/product_form_modal.html' if is_ajax else 'admin/warehouse/product_form.html'

    # Get price rounding mode from settings
    price_rounding = Settings.get_value('warehouse_price_rounding', 'full')

    return render_template(template, form=form, product=None, mode='create', max_images=max_images, price_rounding=price_rounding)


# ==========================================
# Edit Product
# ==========================================
@products_bp.route('/<int:product_id>/edit', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'mod')
def edit_product(product_id):
    """Edit existing product"""

    product = Product.query.get_or_404(product_id)
    form = ProductForm(obj=product)

    # Check if this is an AJAX request (for modal)
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.args.get('modal') == '1'

    # Set product_id for SKU validation
    form.product_id = product_id

    # Pre-select tags and sizes
    if request.method == 'GET':
        form.tags.data = [tag.id for tag in product.tags]
        form.sizes.data = [size.id for size in product.sizes]

    if form.validate_on_submit():
        # Update product fields
        product.name = form.name.data
        product.sku = form.sku.data if form.sku.data else None
        product.ean = form.ean.data if form.ean.data else None
        product.category_id = form.category_id.data if form.category_id.data != 0 else None
        product.manufacturer_id = form.manufacturer_id.data if form.manufacturer_id.data != 0 else None
        product.series_id = form.series_id.data if form.series_id.data != 0 else None
        product.product_type_id = form.product_type_id.data if form.product_type_id.data != 0 else None
        product.length = form.length.data
        product.width = form.width.data
        product.height = form.height.data
        product.weight = form.weight.data
        product.sale_price = form.sale_price.data
        product.purchase_price = form.purchase_price.data
        product.purchase_currency = form.purchase_currency.data
        product.purchase_price_pln = form.purchase_price_pln.data
        product.margin = form.margin.data
        product.quantity = form.quantity.data
        product.description = form.description.data
        product.is_active = form.is_active.data
        product.is_gratis = 'is_gratis' in request.form

        # Only admin can change supplier
        if current_user.role == 'admin':
            product.supplier_id = form.supplier_id.data if form.supplier_id.data != 0 else None

        # Calculate margin
        product.calculate_margin()

        # Update tags
        product.tags = []
        if form.tags.data:
            for tag_id in form.tags.data:
                tag = db.session.get(Tag, tag_id)
                if tag:
                    product.tags.append(tag)

        # Update sizes (on-hand products: max 1 size)
        product.sizes = []
        sizes_data = form.sizes.data or []
        if product.product_type_id:
            from modules.products.models import ProductType
            pt = db.session.get(ProductType, product.product_type_id)
            if pt and pt.slug == 'on-hand' and len(sizes_data) > 1:
                sizes_data = sizes_data[:1]
        for size_id in sizes_data:
            size = db.session.get(Size, size_id)
            if size:
                product.sizes.append(size)

        try:
            db.session.commit()

            # Process image uploads from 10 individual slots
            from utils.image_processor import process_upload, allowed_file
            upload_folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'products')
            uploaded_count = 0

            for slot_num in range(1, 11):  # Slots 1-10
                file_key = f'product_image_{slot_num}'
                if file_key in request.files:
                    file = request.files[file_key]
                    if file and file.filename and allowed_file(file.filename):
                        try:
                            # Check if there's already an image in this slot
                            existing_image = ProductImage.query.filter_by(
                                product_id=product.id,
                                sort_order=slot_num
                            ).first()

                            # If exists, delete the old image files and DB record
                            if existing_image:
                                from utils.image_processor import delete_image_files
                                delete_image_files(existing_image.path_original, existing_image.path_compressed)
                                db.session.delete(existing_image)

                            # Process upload (save original + compressed)
                            image_data = process_upload(file, upload_folder)

                            # Create new ProductImage record
                            # First slot (#1) is always primary
                            is_primary = (slot_num == 1)

                            product_image = ProductImage(
                                product_id=product.id,
                                filename=image_data['filename'],
                                path_original=image_data['path_original'],
                                path_compressed=image_data['path_compressed'],
                                is_primary=is_primary,
                                sort_order=slot_num  # Use slot number as sort order
                            )

                            db.session.add(product_image)
                            uploaded_count += 1

                        except Exception as e:
                            current_app.logger.error(f"Error uploading image for slot {slot_num}: {str(e)}")
                            continue

            if uploaded_count > 0:
                db.session.commit()

            # For AJAX requests (modal), return JSON response
            if is_ajax:
                message = f'Produkt "{product.name}" został zaktualizowany.'
                if uploaded_count > 0:
                    message += f' Przesłano {uploaded_count} zdjęć.'

                return jsonify({
                    'success': True,
                    'message': message,
                    'product_id': product.id,
                    'redirect': url_for('products.list_products')
                })

            # For normal requests, use flash
            flash(f'Produkt "{product.name}" został zaktualizowany.', 'success')
            if uploaded_count > 0:
                flash(f'Przesłano {uploaded_count} zdjęć.', 'success')
            return redirect(url_for('products.edit_product', product_id=product.id))

        except Exception as e:
            db.session.rollback()
            flash(f'Błąd podczas aktualizacji produktu: {str(e)}', 'error')

            # For AJAX requests, return JSON error
            if is_ajax:
                return jsonify({
                    'success': False,
                    'error': str(e)
                }), 400

    # Prepare variant groups data for frontend
    variant_groups_data = []
    if product:
        current_app.logger.info(f"[VARIANT GROUPS] Product ID: {product.id}, Variant Groups Count: {len(product.variant_groups)}")

        for group in product.variant_groups:
            current_app.logger.info(f"[VARIANT GROUPS] Processing group ID: {group.id}, Name: {group.name}, Products count: {len(group.products)}")

            group_products = []
            for p in group.products:
                current_app.logger.info(f"[VARIANT GROUPS]   - Product in group: ID={p.id}, Name={p.name}, Current product ID={product.id}")

                if p.id != product.id:  # Exclude current product
                    primary_image = p.primary_image
                    image_url = f"/static/{primary_image.path_compressed}" if primary_image else "/static/img/product-placeholder.svg"

                    group_products.append({
                        'id': p.id,
                        'name': p.name,
                        'sku': p.sku or '',
                        'image_url': image_url,
                        'series': p.series.name if p.series else 'Brak serii',
                        'type': p.product_type.name if p.product_type else 'Brak typu',
                        'price': float(p.sale_price) if p.sale_price else 0.0
                    })
                    current_app.logger.info(f"[VARIANT GROUPS]   - Added to group_products")
                else:
                    current_app.logger.info(f"[VARIANT GROUPS]   - Skipped (current product)")

            variant_groups_data.append({
                'id': group.id,
                'name': group.name,
                'products': group_products
            })
            current_app.logger.info(f"[VARIANT GROUPS] Group {group.id} final products count: {len(group_products)}")

        current_app.logger.info(f"[VARIANT GROUPS] Final variant_groups_data: {variant_groups_data}")

    # Get max images from settings
    from modules.auth.models import Settings
    base_max_images = Settings.get_value('warehouse_image_max_per_product', 10)

    # Ensure we show at least as many slots as existing images (Option C)
    # This prevents data loss when max_images setting is reduced below existing image count
    existing_images_count = product.images.count() if product else 0
    max_images = max(base_max_images, existing_images_count)

    # Return modal template for AJAX requests, full page for normal requests
    template = 'admin/warehouse/product_form_modal.html' if is_ajax else 'admin/warehouse/product_form.html'

    # Get price rounding mode from settings
    price_rounding = Settings.get_value('warehouse_price_rounding', 'full')

    return render_template(template, form=form, product=product, mode='edit', variant_groups_data=variant_groups_data, max_images=max_images, price_rounding=price_rounding)


# ==========================================
# Delete Product
# ==========================================
@products_bp.route('/<int:product_id>/delete', methods=['POST'])
@login_required
@role_required('admin')  # Only admin can delete
def delete_product(product_id):
    """Delete product"""
    from markupsafe import Markup

    product = Product.query.get_or_404(product_id)
    product_name = product.name

    try:
        # Check if product is referenced in proxy_order_items
        is_in_proxy_orders = db.session.query(ProxyOrderItem).filter(
            ProxyOrderItem.product_id == product_id
        ).first() is not None

        if is_in_proxy_orders:
            # Soft delete - just deactivate
            product.is_active = False
            db.session.commit()
            flash(Markup(
                f'Produkt <strong style="color: #7B2CBF;">{product_name}</strong> został '
                f'<strong style="color: #FFC107;">dezaktywowany</strong> (był używany w zamówieniach magazynowych).'
            ), 'warning')
        else:
            # Hard delete - first delete associated images
            from utils.image_processor import delete_image_files
            for image in product.images:
                try:
                    delete_image_files(image.path_original, image.path_compressed)
                except Exception as file_error:
                    current_app.logger.warning(f"Could not delete image files: {str(file_error)}")
                db.session.delete(image)

            # Now delete product
            db.session.delete(product)
            db.session.commit()
            flash(Markup(f'Produkt <strong style="color: #7B2CBF;">{product_name}</strong> został usunięty.'), 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Błąd podczas usuwania produktu: {str(e)}', 'error')

    return redirect(url_for('products.list_products'))


# ==========================================
# Upload Product Images
# ==========================================
@products_bp.route('/<int:product_id>/images/upload', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def upload_images(product_id):
    """Upload images for product"""
    from utils.image_processor import process_upload, allowed_file

    product = Product.query.get_or_404(product_id)

    if 'images' not in request.files:
        return jsonify({'error': 'No files uploaded'}), 400

    files = request.files.getlist('images')

    if not files:
        return jsonify({'error': 'No files selected'}), 400

    uploaded_images = []
    upload_folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'products')

    for file in files:
        if file and file.filename:
            try:
                # Validate file type
                if not allowed_file(file.filename):
                    continue

                # Process upload (save original + compressed)
                image_data = process_upload(file, upload_folder)

                # Determine if this should be primary image (first image uploaded)
                is_primary = product.images.count() == 0

                # Get next sort order
                max_order = db.session.query(db.func.max(ProductImage.sort_order))\
                    .filter_by(product_id=product_id).scalar() or 0
                next_order = max_order + 1

                # Create ProductImage record
                product_image = ProductImage(
                    product_id=product_id,
                    filename=image_data['filename'],
                    path_original=image_data['path_original'],
                    path_compressed=image_data['path_compressed'],
                    is_primary=is_primary,
                    sort_order=next_order
                )

                db.session.add(product_image)
                db.session.commit()

                uploaded_images.append({
                    'id': product_image.id,
                    'filename': product_image.filename,
                    'path_compressed': product_image.path_compressed,
                    'is_primary': product_image.is_primary
                })

            except Exception as e:
                current_app.logger.error(f"Error uploading image: {str(e)}")
                continue

    if uploaded_images:
        flash(f'{len(uploaded_images)} zdjęć zostało przesłanych.', 'success')
        return jsonify({
            'success': True,
            'message': f'{len(uploaded_images)} zdjęć zostało przesłanych.',
            'images': uploaded_images
        })
    else:
        return jsonify({'error': 'No valid images uploaded'}), 400


# ==========================================
# Delete Product Image
# ==========================================
@products_bp.route('/<int:product_id>/images/<int:image_id>', methods=['DELETE'])
@login_required
@role_required('admin', 'mod')
def delete_image(product_id, image_id):
    """Delete product image"""
    from utils.image_processor import delete_image_files

    image = ProductImage.query.get_or_404(image_id)

    # Verify image belongs to product
    if image.product_id != product_id:
        return jsonify({'error': 'Image does not belong to this product'}), 403

    # Check if this is primary image
    was_primary = image.is_primary

    try:
        # Delete physical files from disk
        try:
            delete_image_files(image.path_original, image.path_compressed)
        except Exception as file_error:
            current_app.logger.warning(f"Could not delete image files: {str(file_error)}")
            # Continue anyway - we'll delete the DB record

        # Delete from database
        db.session.delete(image)

        # If this was primary image, set another image as primary
        new_primary_id = None
        if was_primary:
            new_primary = ProductImage.query.filter_by(product_id=product_id)\
                .order_by(ProductImage.sort_order).first()
            if new_primary:
                new_primary.is_primary = True
                new_primary_id = new_primary.id

        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Zdjęcie zostało usunięte.',
            'new_primary_id': new_primary_id
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting image: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Set Primary Image
# ==========================================
@products_bp.route('/<int:product_id>/images/<int:image_id>/set-primary', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def set_primary_image(product_id, image_id):
    """Set image as primary"""

    product = Product.query.get_or_404(product_id)
    image = ProductImage.query.get_or_404(image_id)

    # Verify image belongs to product
    if image.product_id != product_id:
        return jsonify({'error': 'Image does not belong to this product'}), 403

    try:
        # Remove primary flag from all images
        ProductImage.query.filter_by(product_id=product_id).update({'is_primary': False})

        # Set new primary image
        image.is_primary = True
        db.session.commit()

        return jsonify({'success': True, 'message': 'Zdjęcie główne zostało ustawione.'})

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


# ==========================================
# Quick Add Tag (AJAX)
# ==========================================
@products_bp.route('/tags/quick-add', methods=['POST'])
@login_required
@role_required('admin')
def quick_add_tag():
    """Quick add tag via AJAX"""

    form = QuickTagForm()

    if form.validate_on_submit():
        # Check if tag already exists
        existing_tag = Tag.query.filter_by(name=form.name.data).first()

        if existing_tag:
            return jsonify({'error': 'Tag o tej nazwie już istnieje.'}), 400

        try:
            tag = Tag(name=form.name.data)
            db.session.add(tag)
            db.session.commit()

            return jsonify({
                'success': True,
                'tag': {'id': tag.id, 'name': tag.name}
            })

        except Exception as e:
            db.session.rollback()
            return jsonify({'error': str(e)}), 500

    return jsonify({'error': 'Nieprawidłowe dane formularza.'}), 400


# ==========================================
# Bulk Activate Products
# ==========================================
@products_bp.route('/bulk-activate', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def bulk_activate():
    """Bulk activate products"""

    data = request.get_json()
    product_ids = data.get('product_ids', [])

    if not product_ids:
        return jsonify({'error': 'Nie wybrano żadnych produktów.'}), 400

    try:
        # Update all selected products
        updated_count = Product.query.filter(Product.id.in_(product_ids)).update(
            {'is_active': True},
            synchronize_session=False
        )
        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Aktywowano {updated_count} produktów.',
            'count': updated_count
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error activating products: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Bulk Deactivate Products
# ==========================================
@products_bp.route('/bulk-deactivate', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def bulk_deactivate():
    """Bulk deactivate products"""

    data = request.get_json()
    product_ids = data.get('product_ids', [])

    if not product_ids:
        return jsonify({'error': 'Nie wybrano żadnych produktów.'}), 400

    try:
        # Update all selected products
        updated_count = Product.query.filter(Product.id.in_(product_ids)).update(
            {'is_active': False},
            synchronize_session=False
        )
        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Dezaktywowano {updated_count} produktów.',
            'count': updated_count
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deactivating products: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Bulk Delete Products
# ==========================================
@products_bp.route('/bulk-delete', methods=['POST'])
@login_required
@role_required('admin')  # Only admin can delete
def bulk_delete():
    """Bulk delete products"""
    from markupsafe import Markup

    data = request.get_json()
    product_ids = data.get('product_ids', [])

    if not product_ids:
        return jsonify({'error': 'Nie wybrano żadnych produktów.'}), 400

    try:
        from modules.orders.models import OrderItem
        from modules.client.models import CollectionItem
        from modules.offers.models import OfferSection, OfferSetItem
        from modules.products.models import CartItem, ProductInteraction

        # Check which products are referenced in any orders (proxy, poland, client)
        products_in_proxy = set(
            p.id for p in db.session.query(Product.id).join(
                ProxyOrderItem, Product.id == ProxyOrderItem.product_id
            ).filter(Product.id.in_(product_ids)).all()
        )

        products_in_poland = set(
            p.id for p in db.session.query(Product.id).join(
                PolandOrderItem, Product.id == PolandOrderItem.product_id
            ).filter(Product.id.in_(product_ids)).all()
        )

        products_in_orders = set(
            p.id for p in db.session.query(Product.id).join(
                OrderItem, Product.id == OrderItem.product_id
            ).filter(Product.id.in_(product_ids)).all()
        )

        # Products referenced in ANY order → soft delete (deactivate)
        products_in_any_order = products_in_proxy | products_in_poland | products_in_orders

        # Products that can be safely hard-deleted (not in any order)
        products_to_delete = [pid for pid in product_ids if pid not in products_in_any_order]

        # Products that need soft delete
        products_to_deactivate = [pid for pid in product_ids if pid in products_in_any_order]

        deleted_count = 0
        deactivated_count = 0

        # Hard delete products not in any orders
        if products_to_delete:
            # Delete associated product images (files + DB records)
            from utils.image_processor import delete_image_files
            images_to_delete = ProductImage.query.filter(
                ProductImage.product_id.in_(products_to_delete)
            ).all()

            for image in images_to_delete:
                try:
                    delete_image_files(image.path_original, image.path_compressed)
                except Exception as file_error:
                    current_app.logger.warning(f"Could not delete image files: {str(file_error)}")

            ProductImage.query.filter(ProductImage.product_id.in_(products_to_delete)).delete(
                synchronize_session=False
            )

            # Delete junction table records
            db.session.execute(
                product_tags.delete().where(product_tags.c.product_id.in_(products_to_delete))
            )
            db.session.execute(
                product_sizes.delete().where(product_sizes.c.product_id.in_(products_to_delete))
            )

            # Delete product interactions (analytics, safe to drop)
            ProductInteraction.query.filter(
                ProductInteraction.product_id.in_(products_to_delete)
            ).delete(synchronize_session=False)

            # Remove from client collections
            CollectionItem.query.filter(CollectionItem.product_id.in_(products_to_delete)).update(
                {'product_id': None}, synchronize_session=False
            )

            # Nullify offer references (offers stay, product reference cleared)
            OfferSection.query.filter(OfferSection.product_id.in_(products_to_delete)).update(
                {'product_id': None}, synchronize_session=False
            )
            OfferSection.query.filter(OfferSection.set_product_id.in_(products_to_delete)).update(
                {'set_product_id': None}, synchronize_session=False
            )
            OfferSetItem.query.filter(OfferSetItem.product_id.in_(products_to_delete)).update(
                {'product_id': None}, synchronize_session=False
            )

            # Remove from active shopping carts (ephemeral state)
            CartItem.query.filter(CartItem.product_id.in_(products_to_delete)).delete(
                synchronize_session=False
            )

            # Now delete products
            deleted_count = Product.query.filter(Product.id.in_(products_to_delete)).delete(
                synchronize_session=False
            )

        # Soft delete products in orders (deactivate instead of deleting)
        if products_to_deactivate:
            Product.query.filter(Product.id.in_(products_to_deactivate)).update(
                {'is_active': False},
                synchronize_session=False
            )
            deactivated_count = len(products_to_deactivate)

        db.session.commit()

        # Build response message
        if deleted_count > 0 and deactivated_count > 0:
            message = Markup(
                f'Usunięto <strong style="color: #4CAF50;">{deleted_count}</strong> produktów. '
                f'<strong style="color: #FFC107;">{deactivated_count}</strong> produktów zostało '
                f'dezaktywowanych (były używane w zamówieniach).'
            )
        elif deleted_count > 0:
            message = f'Usunięto {deleted_count} produktów.'
        elif deactivated_count > 0:
            message = Markup(
                f'<strong style="color: #FFC107;">{deactivated_count}</strong> produktów zostało '
                f'dezaktywowanych (były używane w zamówieniach i nie mogą być usunięte).'
            )
        else:
            message = 'Nie usunięto żadnych produktów.'

        return jsonify({
            'success': True,
            'message': message,
            'deleted': deleted_count,
            'deactivated': deactivated_count
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting products: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Bulk Duplicate Products
# ==========================================
@products_bp.route('/bulk-duplicate', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def bulk_duplicate():
    """Bulk duplicate products (1:1 copy with new IDs)"""

    data = request.get_json()
    product_ids = data.get('product_ids', [])

    if not product_ids:
        return jsonify({'error': 'Nie wybrano żadnych produktów.'}), 400

    try:
        duplicated_count = 0
        duplicated_products = []

        for product_id in product_ids:
            original_product = db.session.get(Product, product_id)

            if not original_product:
                continue

            # Create new product with same data
            new_product = Product(
                name=f"{original_product.name} (kopia)",
                sku=None,  # SKU must be unique, so leave empty
                ean=None,  # EAN must be unique, so leave empty
                category_id=original_product.category_id,
                manufacturer_id=original_product.manufacturer_id,
                series_id=original_product.series_id,
                product_type_id=original_product.product_type_id,
                length=original_product.length,
                width=original_product.width,
                height=original_product.height,
                weight=original_product.weight,
                sale_price=original_product.sale_price,
                purchase_price=original_product.purchase_price,
                purchase_currency=original_product.purchase_currency,
                purchase_price_pln=original_product.purchase_price_pln,
                margin=original_product.margin,
                quantity=0,  # Start with 0 quantity for duplicates
                supplier_id=original_product.supplier_id,
                description=original_product.description,
                is_active=False  # Start as inactive for duplicates
            )

            db.session.add(new_product)
            db.session.flush()  # Get new product ID

            # Copy tags
            for tag in original_product.tags:
                new_product.tags.append(tag)

            # Copy sizes
            for size in original_product.sizes:
                new_product.sizes.append(size)

            # Copy images - PHYSICALLY copy files to new locations
            for img in original_product.images:
                try:
                    # Generate new unique filename
                    file_extension = os.path.splitext(img.filename)[1]
                    new_filename = f"{uuid4().hex}{file_extension}"

                    # Get directory paths
                    original_dir = os.path.dirname(img.path_original)
                    compressed_dir = os.path.dirname(img.path_compressed)

                    # Create new file paths
                    new_path_original = os.path.join(original_dir, new_filename)
                    new_path_compressed = os.path.join(compressed_dir, new_filename)

                    # Pełne ścieżki fizyczne (path_original/compressed są relatywne od static/)
                    static_folder = os.path.join(current_app.root_path, 'static')
                    original_full_path = os.path.join(static_folder, img.path_original)
                    compressed_full_path = os.path.join(static_folder, img.path_compressed)
                    new_original_full_path = os.path.join(static_folder, new_path_original)
                    new_compressed_full_path = os.path.join(static_folder, new_path_compressed)

                    # Copy physical files
                    if os.path.exists(original_full_path):
                        shutil.copy2(original_full_path, new_original_full_path)

                    if os.path.exists(compressed_full_path):
                        shutil.copy2(compressed_full_path, new_compressed_full_path)

                    # Create new database record with new paths
                    new_image = ProductImage(
                        product_id=new_product.id,
                        filename=new_filename,
                        path_original=new_path_original,
                        path_compressed=new_path_compressed,
                        is_primary=img.is_primary,
                        sort_order=img.sort_order
                    )
                    db.session.add(new_image)

                except Exception as img_error:
                    # Log error but continue with duplication
                    current_app.logger.error(f"Error copying image {img.filename}: {str(img_error)}")
                    # Don't fail the entire duplication if one image fails

            # Note: We don't copy variant groups as they would create complex relationships

            duplicated_count += 1
            duplicated_products.append(new_product.id)

        db.session.commit()

        return jsonify({
            'success': True,
            'message': f'Zduplikowano {duplicated_count} produktów. Nowe produkty są nieaktywne i mają zerowy stan magazynowy.',
            'count': duplicated_count,
            'duplicated_ids': duplicated_products
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error duplicating products: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Bulk Export Products to CSV
# ==========================================
@products_bp.route('/bulk-export-csv', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def bulk_export_csv():
    """Export selected products to CSV file"""

    data = request.get_json()
    product_ids = data.get('product_ids', [])

    if not product_ids:
        return jsonify({'error': 'Nie wybrano żadnych produktów.'}), 400

    try:
        from sqlalchemy.orm import joinedload
        products = Product.query.options(
            joinedload(Product.tags),
            joinedload(Product.sizes),
            joinedload(Product.variant_groups),
            joinedload(Product.category),
            joinedload(Product.manufacturer),
            joinedload(Product.series),
            joinedload(Product.product_type),
            joinedload(Product.supplier),
        ).filter(Product.id.in_(product_ids)).all()

        if not products:
            return jsonify({'error': 'Nie znaleziono produktów.'}), 404

        # CSV columns matching import format + id
        columns = [
            'id', 'nazwa', 'sku', 'ean', 'kategoria', 'producent', 'seria',
            'typ_produktu', 'cena_sprzedazy', 'cena_zakupu', 'cena_zakupu_pln',
            'waluta_zakupu', 'marza', 'ilosc', 'dlugosc', 'szerokosc',
            'wysokosc', 'waga', 'dostawca', 'tagi', 'rozmiary', 'opis', 'aktywny',
            'grupa_wariantow'
        ]

        # Polish locale: semicolon delimiter, comma decimal separator
        def fmt_decimal(val):
            """Format Decimal with comma as decimal separator for Polish CSV"""
            if val is None:
                return ''
            return str(val).replace('.', ',')

        output = io.StringIO()
        # BOM for Excel compatibility
        output.write('\ufeff')
        writer = csv.writer(output, delimiter=';', quoting=csv.QUOTE_MINIMAL)
        writer.writerow(columns)

        for p in products:
            writer.writerow([
                p.id,
                p.name or '',
                p.sku or '',
                p.ean or '',
                p.category.name if p.category else '',
                p.manufacturer.name if p.manufacturer else '',
                p.series.name if p.series else '',
                p.product_type.name if p.product_type else '',
                fmt_decimal(p.sale_price),
                fmt_decimal(p.purchase_price),
                fmt_decimal(p.purchase_price_pln),
                p.purchase_currency or '',
                fmt_decimal(p.margin),
                p.quantity if p.quantity is not None else '',
                fmt_decimal(p.length),
                fmt_decimal(p.width),
                fmt_decimal(p.height),
                fmt_decimal(p.weight),
                p.supplier.name if p.supplier else '',
                ', '.join(tag.name for tag in p.tags) if p.tags else '',
                ', '.join(s.name for s in p.sizes) if p.sizes else '',
                p.description or '',
                'true' if p.is_active else 'false',
                ', '.join(vg.name for vg in p.variant_groups) if p.variant_groups else '',
            ])

        csv_content = output.getvalue()
        output.close()

        return Response(
            csv_content,
            mimetype='text/csv; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename=produkty_export_{len(products)}.csv'
            }
        )

    except Exception as e:
        current_app.logger.error(f"Error exporting products to CSV: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Save Variant Groups (AJAX)
# ==========================================
@products_bp.route('/<int:product_id>/save-variant-groups', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def save_variant_groups(product_id):
    """Save all variant groups for a product"""

    product = Product.query.get_or_404(product_id)
    data = request.get_json()
    groups_data = data.get('groups', [])

    try:
        from modules.products.models import VariantGroup, variant_products

        # Get all existing groups for this product
        existing_groups = product.variant_groups

        # Track which groups we're keeping
        groups_to_keep = []

        for group_data in groups_data:
            group_name = group_data.get('name', '').strip()
            product_ids = group_data.get('product_ids', [])
            group_id = group_data.get('id')  # May be None for new groups

            if not product_ids:
                continue  # Skip empty groups

            # Ensure current product is in the group
            if product_id not in product_ids:
                product_ids.append(product_id)

            # Create or update group
            if group_id:
                # Existing group
                group = db.session.get(VariantGroup, group_id)
                if group:
                    group.name = group_name
                    groups_to_keep.append(group.id)
            else:
                # New group
                group = VariantGroup(name=group_name)
                db.session.add(group)
                db.session.flush()  # Get the ID
                groups_to_keep.append(group.id)

            # Clear existing products for this group
            db.session.execute(
                variant_products.delete().where(
                    variant_products.c.variant_group_id == group.id
                )
            )

            # Add all products to this group
            for pid in product_ids:
                db.session.execute(
                    variant_products.insert().values(
                        variant_group_id=group.id,
                        product_id=pid
                    )
                )

        # Delete groups that were removed
        for existing_group in existing_groups:
            if existing_group.id not in groups_to_keep:
                # Remove from junction table first
                db.session.execute(
                    variant_products.delete().where(
                        variant_products.c.variant_group_id == existing_group.id
                    )
                )
                # Delete the group
                db.session.delete(existing_group)

        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Grupy wariantowe zostały zapisane.'
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error saving variant groups: {str(e)}")
        return jsonify({'error': str(e)}), 500


# ==========================================
# Search Products for Variants (AJAX)
# ==========================================
@products_bp.route('/search-variants', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def search_variants():
    """Search products for variant groups (debounced AJAX)"""

    query_term = request.args.get('q', '').strip()
    current_product_id = request.args.get('product_id', type=int)
    exclude_group_id = request.args.get('exclude_group_id', type=int)

    if not query_term or len(query_term) < 2:
        return jsonify({'products': []})

    # Base query - search by name, SKU
    query = Product.query.filter(
        Product.is_active == True,
        or_(
            Product.name.like(f'%{query_term}%'),
            Product.sku.like(f'%{query_term}%')
        )
    )

    # If exclude_group_id provided, filter out products already in THIS specific group
    if exclude_group_id:
        # Get products that are already in this group
        from modules.products.models import variant_products
        subquery = db.session.query(variant_products.c.product_id).filter(
            variant_products.c.variant_group_id == exclude_group_id
        )
        query = query.filter(~Product.id.in_(subquery))

    # Limit results
    products = query.limit(20).all()

    # Format results
    results = []
    for product in products:
        # Get primary image URL
        primary_image = product.primary_image
        image_url = f"/static/{primary_image.path_compressed}" if primary_image else "/static/img/product-placeholder.svg"

        results.append({
            'id': product.id,
            'name': product.name,
            'sku': product.sku or '',
            'image_url': image_url,
            'series': product.series.name if product.series else 'Brak serii',
            'type': product.product_type.name if product.product_type else 'Brak typu',
            'price': float(product.sale_price) if product.sale_price else 0.0
        })

    return jsonify({'products': results})


# ==========================================
# Get All Product IDs (for bulk select all pages)
# ==========================================
@products_bp.route('/get-all-ids', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def get_all_product_ids():
    """Get all product IDs matching current filters (for select all pages)"""

    # Build same query as list_products but only return IDs
    query = Product.query

    # Apply same filters as in list_products
    search = request.args.get('search', '')
    category_id = request.args.get('category_id', 0, type=int)
    manufacturer = request.args.get('manufacturer', 0, type=int)
    series = request.args.get('series', 0, type=int)
    is_active = request.args.get('is_active', '')
    stock_filter = request.args.get('stock_filter', '')

    # Apply search filter
    if search:
        search_term = f"%{search}%"
        query = query.filter(
            or_(
                Product.name.like(search_term),
                Product.sku.like(search_term),
                Product.ean.like(search_term)
            )
        )

    # Apply category filter
    if category_id:
        query = query.filter(Product.category_id == category_id)

    # Apply manufacturer filter
    if manufacturer:
        query = query.filter(Product.manufacturer_id == manufacturer)

    # Apply series filter
    if series:
        query = query.filter(Product.series_id == series)

    # Apply status filter
    if is_active != '':
        query = query.filter(Product.is_active == (is_active == '1'))

    # Apply stock filter
    if stock_filter:
        if stock_filter == 'in_stock':
            query = query.filter(Product.quantity > 0)
        elif stock_filter == 'out_of_stock':
            query = query.filter(Product.quantity == 0)
        elif stock_filter == 'low_stock':
            query = query.filter(Product.quantity < 10, Product.quantity > 0)

    # Get all IDs
    product_ids = [p.id for p in query.with_entities(Product.id).all()]

    return jsonify({
        'success': True,
        'product_ids': product_ids,
        'count': len(product_ids)
    })


# ==========================================
# Warehouse Settings
# ==========================================
@products_bp.route('/warehouse/settings', methods=['GET', 'POST'])
@login_required
@role_required('admin', 'mod')
def warehouse_settings():
    """Warehouse settings page"""
    from modules.products.forms import WarehouseSettingsForm
    from modules.auth.models import Settings
    from modules.products.models import Category, Tag, Supplier
    from modules.orders.models import OrderType, OrderStatus
    import json

    form = WarehouseSettingsForm()

    if form.validate_on_submit():
        # Save all settings to database with (value, type) tuples
        settings_map = {
            'warehouse_image_max_size_mb': (str(form.image_max_size_mb.data or 10), 'integer'),
            'warehouse_image_max_dimension': (str(form.image_max_dimension.data or 1600), 'integer'),
            'warehouse_image_quality': (str(form.image_quality.data or 85), 'integer'),
            'warehouse_image_dpi': (str(form.image_dpi.data or 72), 'integer'),
            'warehouse_image_max_per_product': (str(form.image_max_per_product.data or 10), 'integer'),
            'warehouse_image_formats': (form.image_formats.data or 'jpg,jpeg,png,webp,gif', 'string'),

            'warehouse_stock_alert_enabled': (str(form.stock_alert_enabled.data).lower(), 'boolean'),
            'warehouse_stock_alert_threshold': (str(form.stock_alert_threshold.data or 5), 'integer'),
            'warehouse_stock_allow_negative': (str(form.stock_allow_negative.data).lower(), 'boolean'),
            'warehouse_stock_show_out_of_stock': (str(form.stock_show_out_of_stock.data).lower(), 'boolean'),

            'warehouse_default_purchase_currency': (form.default_purchase_currency.data or 'PLN', 'string'),
            'warehouse_currency_source': (form.currency_source.data or 'nbp', 'string'),
            'warehouse_currency_update_frequency': (str(form.currency_update_frequency.data or 24), 'integer'),
            'warehouse_currency_krw_rate': (str(form.currency_krw_rate.data or 0.0032), 'string'),
            'warehouse_currency_usd_rate': (str(form.currency_usd_rate.data or 4.10), 'string'),
            'warehouse_default_margin': (str(form.default_margin.data or 30), 'integer'),
            'warehouse_price_rounding': (form.price_rounding.data or 'full', 'string'),
        }

        # Update or create each setting
        for key, (value, setting_type) in settings_map.items():
            Settings.set_value(key, value, updated_by=current_user.id, type=setting_type)

        db.session.commit()
        flash('Ustawienia magazynu zostały zapisane', 'success')

        # Get active tab from form
        active_tab = request.form.get('active_tab', 'categories')
        return redirect(url_for('products.warehouse_settings', tab=active_tab))

    # Load current settings from database
    form.image_max_size_mb.data = Settings.get_value('warehouse_image_max_size_mb', 10)
    form.image_max_dimension.data = Settings.get_value('warehouse_image_max_dimension', 1600)
    form.image_quality.data = Settings.get_value('warehouse_image_quality', 85)
    form.image_dpi.data = Settings.get_value('warehouse_image_dpi', 72)
    form.image_max_per_product.data = Settings.get_value('warehouse_image_max_per_product', 10)
    form.image_formats.data = Settings.get_value('warehouse_image_formats', 'jpg,jpeg,png,webp,gif')

    form.stock_alert_enabled.data = Settings.get_value('warehouse_stock_alert_enabled', True)
    form.stock_alert_threshold.data = Settings.get_value('warehouse_stock_alert_threshold', 5)
    form.stock_allow_negative.data = Settings.get_value('warehouse_stock_allow_negative', False)
    form.stock_show_out_of_stock.data = Settings.get_value('warehouse_stock_show_out_of_stock', True)

    form.default_purchase_currency.data = Settings.get_value('warehouse_default_purchase_currency', 'PLN')
    form.currency_source.data = Settings.get_value('warehouse_currency_source', 'nbp')
    form.currency_update_frequency.data = Settings.get_value('warehouse_currency_update_frequency', 24)
    form.currency_krw_rate.data = float(Settings.get_value('warehouse_currency_krw_rate', '0.0032'))
    form.currency_usd_rate.data = float(Settings.get_value('warehouse_currency_usd_rate', '4.10'))
    form.default_margin.data = Settings.get_value('warehouse_default_margin', 30)
    form.price_rounding.data = Settings.get_value('warehouse_price_rounding', 'full')

    # Load categories, tags, series, suppliers for display in tabs
    categories = Category.query.order_by(Category.sort_order, Category.name).all()
    tags = Tag.query.order_by(Tag.name).all()
    sizes = Size.query.order_by(Size.name).all()
    from modules.products.models import ProductSeries, Manufacturer
    series = ProductSeries.query.filter_by(is_active=True).order_by(ProductSeries.name).all()
    manufacturers = Manufacturer.query.filter_by(is_active=True).order_by(Manufacturer.name).all()
    suppliers = Supplier.query.order_by(Supplier.name).all()

    # Get last currency update
    currency_last_update = Settings.get_value('warehouse_currency_last_update', None)
    currency_last_update_source = Settings.get_value('warehouse_currency_last_update_source', None)

    return render_template('admin/warehouse/settings.html',
                           form=form,
                           categories=categories,
                           tags=tags,
                           sizes=sizes,
                           series=series,
                           manufacturers=manufacturers,
                           suppliers=suppliers,
                           currency_last_update=currency_last_update,
                           currency_last_update_source=currency_last_update_source)


# ==========================================
# Category Management
# ==========================================

@products_bp.route('/categories/create', methods=['POST'])
@login_required
@role_required('admin')
def create_category():
    """Create new category"""
    form = CategoryForm()

    # Populate parent_id choices
    categories = Category.query.order_by(Category.name).all()
    form.parent_id.choices = [(0, '-- Brak (kategoria główna) --')] + [
        (c.id, c.name) for c in categories
    ]

    if form.validate_on_submit():
        try:
            category = Category(
                name=form.name.data,
                parent_id=form.parent_id.data if form.parent_id.data != 0 else None,
                is_active=form.is_active.data
            )

            db.session.add(category)
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Kategoria została dodana',
                'category': {
                    'id': category.id,
                    'name': category.name,
                    'parent_id': category.parent_id,
                    'is_active': category.is_active
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error creating category: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas dodawania kategorii'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/categories/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_category(id):
    """Edit existing category"""
    category = Category.query.get_or_404(id)
    form = CategoryForm(obj=category)

    # Populate parent_id choices (exclude self and children)
    categories = Category.query.filter(Category.id != id).order_by(Category.name).all()
    form.parent_id.choices = [(0, '-- Brak (kategoria główna) --')] + [
        (c.id, c.name) for c in categories if c.parent_id != id
    ]

    if form.validate_on_submit():
        try:
            category.name = form.name.data
            category.parent_id = form.parent_id.data if form.parent_id.data != 0 else None
            category.is_active = form.is_active.data

            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Kategoria została zaktualizowana',
                'category': {
                    'id': category.id,
                    'name': category.name,
                    'parent_id': category.parent_id,
                    'is_active': category.is_active
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error updating category: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji kategorii'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/categories/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_category(id):
    """Delete category"""
    category = Category.query.get_or_404(id)

    try:
        # Check if category has products
        products_count = Product.query.filter_by(category_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć kategorii. Jest przypisana do {products_count} produktów.'
            }), 400

        # Check if category has children
        children_count = Category.query.filter_by(parent_id=id).count()
        if children_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć kategorii. Ma {children_count} podkategorii.'
            }), 400

        db.session.delete(category)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Kategoria została usunięta'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting category: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania kategorii'}), 500


@products_bp.route('/categories/<int:id>', methods=['GET'])
@login_required
@role_required('admin')
def get_category(id):
    """Get category data for editing"""
    category = Category.query.get_or_404(id)

    # Get parent choices (exclude self and children)
    categories = Category.query.filter(Category.id != id).order_by(Category.name).all()
    parent_choices = [{'value': 0, 'label': '-- Brak (kategoria główna) --'}] + [
        {'value': c.id, 'label': c.name} for c in categories if c.parent_id != id
    ]

    return jsonify({
        'success': True,
        'category': {
            'id': category.id,
            'name': category.name,
            'parent_id': category.parent_id or 0,
            'is_active': category.is_active
        },
        'parent_choices': parent_choices
    })


# ==========================================
# Tag Management
# ==========================================

@products_bp.route('/tags/create', methods=['POST'])
@login_required
@role_required('admin')
def create_tag():
    """Create new tag"""
    form = TagForm()

    if form.validate_on_submit():
        try:
            # Check if tag already exists
            existing_tag = Tag.query.filter_by(name=form.name.data).first()
            if existing_tag:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Tag o tej nazwie już istnieje'}
                }), 400

            tag = Tag(name=form.name.data)
            db.session.add(tag)
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Tag został dodany',
                'tag': {
                    'id': tag.id,
                    'name': tag.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error creating tag: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas dodawania taga'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/tags/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_tag(id):
    """Edit existing tag"""
    tag = Tag.query.get_or_404(id)
    form = TagForm(obj=tag)

    if form.validate_on_submit():
        try:
            # Check if another tag with this name exists
            existing_tag = Tag.query.filter(
                Tag.name == form.name.data,
                Tag.id != id
            ).first()

            if existing_tag:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Tag o tej nazwie już istnieje'}
                }), 400

            tag.name = form.name.data
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Tag został zaktualizowany',
                'tag': {
                    'id': tag.id,
                    'name': tag.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error updating tag: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji taga'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/tags/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_tag(id):
    """Delete tag"""
    tag = Tag.query.get_or_404(id)

    try:
        # Check if tag is assigned to products
        products_count = db.session.query(product_tags).filter_by(tag_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć taga. Jest przypisany do {products_count} produktów.'
            }), 400

        db.session.delete(tag)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Tag został usunięty'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting tag: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania taga'}), 500


# ==========================================
# Size Management
# ==========================================

@products_bp.route('/sizes/create', methods=['POST'])
@login_required
@role_required('admin')
def create_size():
    """Create new size"""
    name = request.form.get('name', '').strip()
    if not name:
        return jsonify({'success': False, 'errors': {'name': 'Nazwa rozmiaru jest wymagana'}}), 400

    try:
        existing = Size.query.filter(Size.name.ilike(name)).first()
        if existing:
            return jsonify({'success': False, 'errors': {'name': 'Rozmiar o tej nazwie już istnieje'}}), 400

        size = Size(name=name)
        db.session.add(size)
        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Rozmiar został dodany',
            'size': {'id': size.id, 'name': size.name}
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error creating size: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas dodawania rozmiaru'}), 500


@products_bp.route('/sizes/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_size(id):
    """Edit existing size"""
    size = Size.query.get_or_404(id)
    name = request.form.get('name', '').strip()
    if not name:
        return jsonify({'success': False, 'errors': {'name': 'Nazwa rozmiaru jest wymagana'}}), 400

    try:
        existing = Size.query.filter(Size.name.ilike(name), Size.id != id).first()
        if existing:
            return jsonify({'success': False, 'errors': {'name': 'Rozmiar o tej nazwie już istnieje'}}), 400

        size.name = name
        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Rozmiar został zaktualizowany',
            'size': {'id': size.id, 'name': size.name}
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating size: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji rozmiaru'}), 500


@products_bp.route('/sizes/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_size(id):
    """Delete size"""
    size = Size.query.get_or_404(id)

    try:
        products_count = db.session.query(product_sizes).filter_by(size_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć rozmiaru. Jest przypisany do {products_count} produktów.'
            }), 400

        db.session.delete(size)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Rozmiar został usunięty'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting size: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania rozmiaru'}), 500


@products_bp.route('/sizes/<int:id>', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def get_size(id):
    """Get size details"""
    size = Size.query.get_or_404(id)
    return jsonify({
        'success': True,
        'size': {
            'id': size.id,
            'name': size.name,
            'product_count': db.session.query(product_sizes).filter_by(size_id=id).count()
        }
    })


# ==========================================
# Series Management
# ==========================================

@products_bp.route('/series/create', methods=['POST'])
@login_required
@role_required('admin')
def create_series():
    """Create new product series"""
    from modules.products.forms import SeriesForm
    from modules.products.models import ProductSeries

    form = SeriesForm()

    if form.validate_on_submit():
        try:
            # Check if series already exists
            existing_series = ProductSeries.query.filter_by(name=form.name.data).first()
            if existing_series:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Seria o tej nazwie już istnieje'}
                }), 400

            series = ProductSeries(name=form.name.data)
            db.session.add(series)
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Seria została dodana',
                'series': {
                    'id': series.id,
                    'name': series.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error creating series: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas dodawania serii'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/series/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_series(id):
    """Edit existing product series"""
    from modules.products.forms import SeriesForm
    from modules.products.models import ProductSeries

    series = ProductSeries.query.get_or_404(id)
    form = SeriesForm(obj=series)

    if form.validate_on_submit():
        try:
            # Check if another series with this name exists
            existing_series = ProductSeries.query.filter(
                ProductSeries.name == form.name.data,
                ProductSeries.id != id
            ).first()

            if existing_series:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Seria o tej nazwie już istnieje'}
                }), 400

            series.name = form.name.data
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Seria została zaktualizowana',
                'series': {
                    'id': series.id,
                    'name': series.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error updating series: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji serii'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/series/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_series(id):
    """Delete product series"""
    from modules.products.models import ProductSeries

    series = ProductSeries.query.get_or_404(id)

    try:
        # Check if series is assigned to products
        products_count = Product.query.filter_by(series_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć serii. Jest przypisana do {products_count} produktów.'
            }), 400

        db.session.delete(series)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Seria została usunięta'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting series: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania serii'}), 500


@products_bp.route('/series/<int:id>', methods=['GET'])
@login_required
@role_required('admin')
def get_series(id):
    """Get series data for editing"""
    from modules.products.models import ProductSeries

    series = ProductSeries.query.get_or_404(id)

    return jsonify({
        'id': series.id,
        'name': series.name
    })


# ==========================================
# MANUFACTURERS MANAGEMENT ENDPOINTS
# ==========================================

@products_bp.route('/manufacturers/create', methods=['POST'])
@login_required
@role_required('admin')
def create_manufacturer():
    """Create new manufacturer"""
    from modules.products.forms import ManufacturerForm
    from modules.products.models import Manufacturer

    form = ManufacturerForm()

    if form.validate_on_submit():
        try:
            # Check if manufacturer already exists
            existing_manufacturer = Manufacturer.query.filter_by(name=form.name.data).first()
            if existing_manufacturer:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Producent o tej nazwie już istnieje'}
                }), 400

            manufacturer = Manufacturer(name=form.name.data)
            db.session.add(manufacturer)
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Producent został dodany',
                'manufacturer': {
                    'id': manufacturer.id,
                    'name': manufacturer.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error creating manufacturer: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas dodawania producenta'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/manufacturers/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_manufacturer(id):
    """Edit existing manufacturer"""
    from modules.products.forms import ManufacturerForm
    from modules.products.models import Manufacturer

    manufacturer = Manufacturer.query.get_or_404(id)
    form = ManufacturerForm(obj=manufacturer)

    if form.validate_on_submit():
        try:
            # Check if another manufacturer with this name exists
            existing_manufacturer = Manufacturer.query.filter(
                Manufacturer.name == form.name.data,
                Manufacturer.id != id
            ).first()

            if existing_manufacturer:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Producent o tej nazwie już istnieje'}
                }), 400

            manufacturer.name = form.name.data
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Producent został zaktualizowany',
                'manufacturer': {
                    'id': manufacturer.id,
                    'name': manufacturer.name
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error updating manufacturer: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji producenta'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/manufacturers/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_manufacturer(id):
    """Delete manufacturer"""
    from modules.products.models import Manufacturer

    manufacturer = Manufacturer.query.get_or_404(id)

    try:
        # Check if manufacturer is assigned to products
        products_count = Product.query.filter_by(manufacturer_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć producenta. Jest przypisany do {products_count} produktów.'
            }), 400

        db.session.delete(manufacturer)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Producent został usunięty'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting manufacturer: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania producenta'}), 500


@products_bp.route('/manufacturers/<int:id>', methods=['GET'])
@login_required
@role_required('admin')
def get_manufacturer(id):
    """Get manufacturer data for editing"""
    from modules.products.models import Manufacturer

    manufacturer = Manufacturer.query.get_or_404(id)

    return jsonify({
        'id': manufacturer.id,
        'name': manufacturer.name
    })


# ==================== Supplier Management ====================

@products_bp.route('/suppliers/<int:id>', methods=['GET'])
@login_required
@role_required('admin')
def get_supplier(id):
    """Get supplier data for editing"""
    supplier = Supplier.query.get_or_404(id)

    return jsonify({
        'id': supplier.id,
        'name': supplier.name,
        'contact_email': supplier.contact_email,
        'contact_phone': supplier.contact_phone,
        'country': supplier.country,
        'notes': supplier.notes,
        'is_active': supplier.is_active
    })

@products_bp.route('/suppliers/create', methods=['POST'])
@login_required
@role_required('admin')
def create_supplier():
    """Create new supplier"""
    form = SupplierForm()

    if form.validate_on_submit():
        try:
            # Check if supplier already exists
            existing_supplier = Supplier.query.filter_by(name=form.name.data).first()
            if existing_supplier:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Dostawca o tej nazwie już istnieje'}
                }), 400

            supplier = Supplier(
                name=form.name.data,
                contact_email=form.contact_email.data,
                contact_phone=form.contact_phone.data,
                country=form.country.data,
                notes=form.notes.data,
                is_active=form.is_active.data
            )
            db.session.add(supplier)
            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Dostawca został dodany',
                'supplier': {
                    'id': supplier.id,
                    'name': supplier.name,
                    'contact_email': supplier.contact_email or '',
                    'contact_phone': supplier.contact_phone or '',
                    'country': supplier.country or '',
                    'notes': supplier.notes or '',
                    'is_active': supplier.is_active
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error creating supplier: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas dodawania dostawcy'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/suppliers/<int:id>/edit', methods=['POST'])
@login_required
@role_required('admin')
def edit_supplier(id):
    """Edit existing supplier"""
    supplier = Supplier.query.get_or_404(id)
    form = SupplierForm(obj=supplier)

    if form.validate_on_submit():
        try:
            # Check if another supplier with this name exists
            existing_supplier = Supplier.query.filter(
                Supplier.name == form.name.data,
                Supplier.id != id
            ).first()

            if existing_supplier:
                return jsonify({
                    'success': False,
                    'errors': {'name': 'Dostawca o tej nazwie już istnieje'}
                }), 400

            supplier.name = form.name.data
            supplier.contact_email = form.contact_email.data
            supplier.contact_phone = form.contact_phone.data
            supplier.country = form.country.data
            supplier.notes = form.notes.data
            supplier.is_active = form.is_active.data

            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Dostawca został zaktualizowany',
                'supplier': {
                    'id': supplier.id,
                    'name': supplier.name,
                    'contact_email': supplier.contact_email or '',
                    'contact_phone': supplier.contact_phone or '',
                    'country': supplier.country or '',
                    'notes': supplier.notes or '',
                    'is_active': supplier.is_active
                }
            })
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error updating supplier: {str(e)}")
            return jsonify({'success': False, 'message': 'Błąd podczas aktualizacji dostawcy'}), 500

    # Return validation errors
    errors = {field: errors[0] for field, errors in form.errors.items()}
    return jsonify({'success': False, 'errors': errors}), 400


@products_bp.route('/suppliers/<int:id>', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_supplier(id):
    """Delete supplier"""
    supplier = Supplier.query.get_or_404(id)

    try:
        # Check if supplier is assigned to products
        products_count = Product.query.filter_by(supplier_id=id).count()
        if products_count > 0:
            return jsonify({
                'success': False,
                'message': f'Nie można usunąć dostawcy. Jest przypisany do {products_count} produktów.'
            }), 400

        db.session.delete(supplier)
        db.session.commit()

        return jsonify({'success': True, 'message': 'Dostawca został usunięty'})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting supplier: {str(e)}")
        return jsonify({'success': False, 'message': 'Błąd podczas usuwania dostawcy'}), 500


@products_bp.route('/tags/<int:id>', methods=['GET'])
@login_required
@role_required('admin')
def get_tag(id):
    """Get tag data for editing"""
    tag = Tag.query.get_or_404(id)

    return jsonify({
        'success': True,
        'tag': {
            'id': tag.id,
            'name': tag.name
        }
    })


# ==========================================
# Stock Orders (Zamówienia produktów)
# ==========================================

def get_products_to_order():
    """
    Calculate products that need to be ordered based on customer orders.
    Returns list of products with aggregated quantities minus already ordered in ProxyOrders.

    Hardcoded rules:
    - Exclusive: order_type='exclusive', status='oczekujace',
      ALL orders from the same offer page must have E1 payment approved
    - Pre-order: order_type='pre_order', status='nowe', E1 payment approved (per order)
    - Bonus/gratis items (is_bonus=True) are excluded
    """
    from modules.products.models import ProxyOrder, ProxyOrderItem
    from modules.orders.models import Order, OrderItem, PaymentConfirmation
    from modules.offers.models import OfferPage
    from sqlalchemy import func

    # --- EXCLUSIVE: Only include items from offer pages where ALL orders have E1 approved ---

    # Count total exclusive orders per offer page (status=oczekujace)
    total_per_page = db.session.query(
        Order.offer_page_id,
        func.count(Order.id).label('total_orders')
    ).filter(
        Order.order_type == 'exclusive',
        Order.status == 'oczekujace',
        Order.offer_page_id.isnot(None)
    ).group_by(Order.offer_page_id).subquery()

    # Count exclusive orders per offer page that have E1 approved
    paid_per_page = db.session.query(
        Order.offer_page_id,
        func.count(db.distinct(Order.id)).label('paid_orders')
    ).join(
        PaymentConfirmation,
        db.and_(
            PaymentConfirmation.order_id == Order.id,
            PaymentConfirmation.payment_stage == 'product',
            PaymentConfirmation.status == 'approved'
        )
    ).filter(
        Order.order_type == 'exclusive',
        Order.status == 'oczekujace',
        Order.offer_page_id.isnot(None)
    ).group_by(Order.offer_page_id).subquery()

    # Offer pages where ALL orders have paid E1
    fully_paid_pages = db.session.query(
        total_per_page.c.offer_page_id
    ).join(
        paid_per_page,
        total_per_page.c.offer_page_id == paid_per_page.c.offer_page_id
    ).filter(
        total_per_page.c.total_orders == paid_per_page.c.paid_orders
    ).subquery()

    # Exclusive items from fully paid pages (excluding gratis)
    exclusive_items = db.session.query(
        OrderItem.product_id.label('pid'),
        Order.payment_stages.label('pstages'),
        func.sum(OrderItem.quantity).label('qty')
    ).join(
        Order, OrderItem.order_id == Order.id
    ).filter(
        Order.order_type == 'exclusive',
        Order.status == 'oczekujace',
        Order.offer_page_id.in_(db.session.query(fully_paid_pages.c.offer_page_id)),
        OrderItem.is_bonus == False,
        OrderItem.product_id.isnot(None)
    ).group_by(OrderItem.product_id, Order.payment_stages)

    # --- PRE-ORDER: Per order, E1 approved (excluding gratis) ---
    preorder_items = db.session.query(
        OrderItem.product_id.label('pid'),
        Order.payment_stages.label('pstages'),
        func.sum(OrderItem.quantity).label('qty')
    ).join(
        Order, OrderItem.order_id == Order.id
    ).join(
        PaymentConfirmation,
        db.and_(
            PaymentConfirmation.order_id == Order.id,
            PaymentConfirmation.payment_stage == 'product',
            PaymentConfirmation.status == 'approved'
        )
    ).filter(
        Order.order_type == 'pre_order',
        Order.status == 'nowe',
        OrderItem.is_bonus == False,
        OrderItem.product_id.isnot(None)
    ).group_by(OrderItem.product_id, Order.payment_stages)

    # Combine exclusive + pre-order with UNION ALL
    combined = exclusive_items.union_all(preorder_items).subquery()

    # Re-aggregate after union (same product may appear in both)
    customer_orders_subq = db.session.query(
        combined.c.pid.label('product_id'),
        combined.c.pstages.label('payment_stages'),
        func.sum(combined.c.qty).label('total_ordered')
    ).group_by(combined.c.pid, combined.c.pstages).subquery()

    # Step 2: Produkty już zamówione u dostawców (nie anulowane) — per (product_id, order_type)
    already_ordered_subq = db.session.query(
        ProxyOrderItem.product_id,
        ProxyOrder.order_type,
        func.sum(ProxyOrderItem.quantity).label('already_ordered')
    ).join(
        ProxyOrder, ProxyOrderItem.proxy_order_id == ProxyOrder.id
    ).filter(
        ProxyOrder.status != 'anulowane'
    ).group_by(ProxyOrderItem.product_id, ProxyOrder.order_type).subquery()

    # Step 3: Pobierz produkty z zamówieniami klientów
    from sqlalchemy.sql import func as sql_func
    results = db.session.query(
        Product,
        customer_orders_subq.c.payment_stages,
        customer_orders_subq.c.total_ordered,
    ).join(
        customer_orders_subq, Product.id == customer_orders_subq.c.product_id
    ).all()

    # Pobierz already_ordered per (product_id, payment_stages)
    ORDER_TYPE_TO_STAGES = {'proxy': 4, 'polska': 3}
    already_map = {}
    for product_id, order_type, already in db.session.query(
        already_ordered_subq.c.product_id,
        already_ordered_subq.c.order_type,
        already_ordered_subq.c.already_ordered
    ).all():
        ps = ORDER_TYPE_TO_STAGES.get(order_type)
        if ps:
            already_map[(product_id, ps)] = already_map.get((product_id, ps), 0) + already

    # Buduj listę — odejmuj already_ordered per (product_id, payment_stages)
    products_to_order = []
    for product, payment_stages, total_ordered in results:
        already = already_map.get((product.id, payment_stages), 0)
        to_order = total_ordered - already
        if to_order > 0:
            products_to_order.append({
                'product': product,
                'total_ordered': total_ordered,
                'already_ordered': already,
                'to_order': to_order,
                'payment_stages': payment_stages,
            })

    return products_to_order


STOCK_ORDER_SORT_COLUMNS = {
    # klucz z URL -> nazwa atrybutu modelu (wspólna dla ProxyOrder i PolandOrder)
    'order_number': 'order_number',
    'status': 'status',
    'status_changed': 'updated_at',
    'date': 'created_at',
}


def _apply_stock_order_filters(query, model, filters):
    """
    Filtry wspólne dla zakładek PROXY / Polska / Archiwum.

    Wcześniej robił to JavaScript na wyrenderowanych wierszach — po podzieleniu
    listy na strony filtrowałby tylko widoczne pozycje, więc logika musiała
    trafić do zapytania.
    """
    from datetime import datetime

    if filters['q']:
        query = query.filter(model.order_number.ilike(f"%{filters['q']}%"))

    if filters['tracking'] and hasattr(model, 'tracking_number'):
        query = query.filter(model.tracking_number.ilike(f"%{filters['tracking']}%"))

    if filters['statuses']:
        query = query.filter(model.status.in_(filters['statuses']))

    # Zakres dat = polskie doby (granice przeliczone na UTC)
    if filters['date_from']:
        try:
            start, _ = pl_day_bounds_utc(datetime.strptime(filters['date_from'], '%Y-%m-%d').date())
            query = query.filter(model.created_at >= start)
        except ValueError:
            pass  # śmieci w URL ignorujemy zamiast wywracać stronę

    if filters['date_to']:
        try:
            # Data „do" ma obejmować cały dzień, a created_at trzyma godzinę.
            _, end = pl_day_bounds_utc(datetime.strptime(filters['date_to'], '%Y-%m-%d').date())
            query = query.filter(model.created_at < end)
        except ValueError:
            pass

    return query


def _apply_stock_order_sort(query, model, sort_key, direction, amount_attr):
    """Sortowanie zakładek zamówień; domyślnie najnowsze na górze."""
    if sort_key == 'amount':
        column = getattr(model, amount_attr)
    elif sort_key in STOCK_ORDER_SORT_COLUMNS:
        column = getattr(model, STOCK_ORDER_SORT_COLUMNS[sort_key])
    else:
        return query.order_by(model.created_at.desc(), model.id.desc())

    query = query.order_by(column.asc() if direction == 'asc' else column.desc())
    # Stabilny rozstrzygacz remisów — bez niego ta sama pozycja mogłaby się
    # pojawić na dwóch stronach paginacji.
    return query.order_by(model.id.desc())


# Filtr cła w zakładkach Polska / Archiwum. Stan partii wynika z jej pozycji
# (PolandOrderItem.customs_vat_percentage: NULL = nie wpisano, 0 = bez podatku,
# > 0 = naliczono):
#   brak      — choć jedna pozycja bez wpisu (także partie uzupełnione częściowo),
#   zero      — wszystko wpisane, same zera,
#   naliczone — wszystko wpisane, choć jedna stawka > 0.
# Anulowane partie nie mają stanu cła — nikt nie dopisuje im cła.
CUSTOMS_FILTERS = ('brak', 'zero', 'naliczone')


def _poland_customs_stats():
    """Podzapytanie: liczba pozycji, pustych stawek i stawek > 0 na partię."""
    from sqlalchemy import func, case
    from modules.products.models import PolandOrderItem

    return db.session.query(
        PolandOrderItem.poland_order_id.label('poland_order_id'),
        func.count(PolandOrderItem.id).label('wszystkie'),
        func.sum(case((PolandOrderItem.customs_vat_percentage.is_(None), 1), else_=0)).label('puste'),
        func.sum(case((PolandOrderItem.customs_vat_percentage > 0, 1), else_=0)).label('dodatnie'),
    ).group_by(PolandOrderItem.poland_order_id).subquery()


def _apply_customs_filter(query, state, stats=None):
    """Zawęża zapytanie o partie (PolandOrder) do jednego stanu cła."""
    from sqlalchemy import and_
    from modules.products.models import PolandOrder

    if state not in CUSTOMS_FILTERS:
        return query
    stats = stats if stats is not None else _poland_customs_stats()
    warunek = {
        'brak': stats.c.puste > 0,
        'zero': and_(stats.c.puste == 0, stats.c.dodatnie == 0),
        'naliczone': and_(stats.c.puste == 0, stats.c.dodatnie > 0),
    }[state]
    return query.join(stats, stats.c.poland_order_id == PolandOrder.id).filter(
        PolandOrder.status != 'anulowane', warunek)


def _customs_counts(base_query):
    """Liczby na przyciskach filtra cła — z uwzględnieniem pozostałych filtrów."""
    stats = _poland_customs_stats()
    liczby = {'': base_query.order_by(None).count()}
    for stan in CUSTOMS_FILTERS:
        liczby[stan] = _apply_customs_filter(base_query, stan, stats).order_by(None).count()
    return liczby


def _customs_badges(orders):
    """Plakietki „BRAK CŁA" / „CŁO x/y" dla partii z widocznej strony.

    Zwraca {partia_id: (wpisane, wszystkie)} tylko dla partii, którym czegoś
    brakuje; partie z kompletem wpisów i anulowane plakietki nie dostają.
    """
    ids = [o.id for o in orders if o.status != 'anulowane']
    if not ids:
        return {}
    stats = _poland_customs_stats()
    wiersze = db.session.query(stats.c.poland_order_id, stats.c.wszystkie, stats.c.puste).filter(
        stats.c.poland_order_id.in_(ids), stats.c.puste > 0).all()
    return {oid: (int(wszystkie) - int(puste), int(wszystkie)) for oid, wszystkie, puste in wiersze}


def _read_stock_order_filters():
    """Parametry filtrów i sortowania z URL (wspólne nazwy dla wszystkich zakładek)."""
    customs = (request.args.get('customs') or '').strip()
    return {
        'customs': customs if customs in CUSTOMS_FILTERS else '',
        'q': (request.args.get('q') or '').strip(),
        'tracking': (request.args.get('tracking') or '').strip(),
        'date_from': (request.args.get('date_from') or '').strip(),
        'date_to': (request.args.get('date_to') or '').strip(),
        'statuses': [s for s in request.args.getlist('status') if s],
        'sort': (request.args.get('sort') or '').strip(),
        'dir': 'asc' if request.args.get('dir') == 'asc' else 'desc',
    }


def _filter_products_to_order(products, filters, payment_filter):
    """
    Zakładka „Do zamówienia" nie ma zapytania — pozycje powstają w Pythonie
    z kilku źródeł (get_products_to_order), więc filtr też jest tutaj.
    """
    result = products

    if filters['q']:
        needle = filters['q'].lower()
        result = [p for p in result if needle in (p['product'].name or '').lower()]

    if payment_filter in ('proxy', 'polska'):
        want_proxy = payment_filter == 'proxy'
        result = [p for p in result if (p.get('payment_stages') == 4) == want_proxy]

    return result


def _sort_products_to_order(products, filters, price_map):
    """
    Sortowanie zakładki „Do zamówienia".

    Cena i wartość zakupu liczą się z mapy cen efektywnych (przeliczenie walut),
    a nie prosto z kolumny — inaczej kolejność nie zgadzałaby się z tym, co
    widać w tabeli dla produktów bez ceny w PLN.
    """
    sort_key = filters['sort']
    if not sort_key:
        return products

    def cena(item):
        return price_map.get(item['product'].id, {}).get('pln') or 0

    klucze = {
        'product_name': lambda p: (p['product'].name or '').lower(),
        'sku': lambda p: (p['product'].sku or '').lower(),
        'quantity': lambda p: p['to_order'],
        'payment_type': lambda p: 'proxy' if p.get('payment_stages') == 4 else 'polska',
        'purchase_price': cena,
        'purchase_value': lambda p: p['to_order'] * cena(p),
    }
    if sort_key not in klucze:
        return products

    return sorted(products, key=klucze[sort_key], reverse=(filters['dir'] == 'desc'))


ITEMS_PREVIEW_LIMIT = 3


def load_items_preview(item_model, fk_column, order_ids, limit=ITEMS_PREVIEW_LIMIT,
                       cost_columns=()):
    """
    Podgląd pozycji zamówień bez lawiny zapytań.

    Zwraca {order_id: {'items': [obiekty], 'total': int, 'rows': [krotki]}}.

    Dwa zapytania na całą stronę zamiast dwóch na każdą pozycję:
      1. lekkie — same kolumny (id, order_id, product_id, ilość, koszty) dla
         WSZYSTKICH pozycji widocznych zamówień; potrzebne do liczników i sum,
         a waży tyle co nic, bo nie tworzy obiektów ORM;
      2. pełne — tylko pierwsze `limit` pozycji na zamówienie, z dociągniętym
         produktem i jego zdjęciami (joinedload), bo bez tego każda pozycja
         dobierała je osobno.

    Resztę pozycji dociąga na żądanie endpoint stock_order_items.
    """
    from sqlalchemy.orm import joinedload
    from modules.products.models import Product

    puste = {}
    if not order_ids:
        return puste

    kolumny = [fk_column, item_model.id, item_model.product_id, item_model.quantity]
    kolumny += [getattr(item_model, nazwa) for nazwa in cost_columns]

    wiersze = db.session.query(*kolumny).filter(
        fk_column.in_(order_ids)
    ).order_by(fk_column, item_model.id).all()

    podglad = {oid: {'items': [], 'total': 0, 'rows': []} for oid in order_ids}
    do_pobrania = []
    for wiersz in wiersze:
        wpis = podglad.setdefault(wiersz[0], {'items': [], 'total': 0, 'rows': []})
        wpis['total'] += 1
        wpis['rows'].append(wiersz)
        if wpis['total'] <= limit:
            do_pobrania.append(wiersz[1])

    if do_pobrania:
        pozycje = item_model.query.options(
            joinedload(item_model.product)
        ).filter(item_model.id.in_(do_pobrania)).order_by(item_model.id).all()
        for pozycja in pozycje:
            podglad[getattr(pozycja, fk_column.key)]['items'].append(pozycja)

    return podglad


def _prices_for_preview(preview):
    """
    Ceny efektywne dla WSZYSTKICH produktów z widocznych zamówień — także tych
    spoza podglądu, bo sumy w kolumnie kosztów obejmują całe zamówienie.
    Produkty pobierane jednym zapytaniem po unikalnych identyfikatorach.
    """
    product_ids = {w[2] for dane in preview.values() for w in dane['rows'] if w[2]}
    if not product_ids:
        return {}
    return _effective_pln_from_products(
        Product.query.filter(Product.id.in_(product_ids)).all())


def poland_items_totals(rows, prices):
    """
    Sumy wiersza zamówienia do Polski liczone ze WSZYSTKICH pozycji.

    Szablon sumował je w pętli po `order.items`; po ograniczeniu widoku do
    trzech pozycji taka suma pokazywałaby część kosztów jako całość, więc
    liczymy ją tutaj — z lekkich krotek, nie z obiektów.
    """
    sumy = {'purchase': 0, 'purchase_orig': 0, 'currency': None,
            'shipping': 0, 'customs': 0}

    for _, _, product_id, quantity, shipping_cost, customs_vat in rows:
        ceny = prices.get(product_id) or {}
        pln = ceny.get('pln') or 0
        sumy['purchase'] += pln * quantity
        if ceny.get('currency') and ceny['currency'] != 'PLN':
            sumy['purchase_orig'] += (ceny.get('original') or 0) * quantity
            sumy['currency'] = ceny['currency']
        sumy['shipping'] += shipping_cost or 0
        sumy['customs'] += customs_vat or 0

    return sumy


@products_bp.route('/stock-orders/items/<kind>/<int:order_id>', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def stock_order_items(kind, order_id):
    """
    Wszystkie pozycje jednego zamówienia — dociągane po kliknięciu
    „Pokaż wszystkie". Zwraca gotowy fragment HTML z tych samych makr, co lista,
    żeby widok dociągnięty nie rozjechał się z wyrenderowanym od razu.
    """
    from sqlalchemy.orm import joinedload
    from modules.products.models import ProxyOrder, ProxyOrderItem, PolandOrder, PolandOrderItem

    if kind not in ('proxy', 'poland'):
        abort(404)

    if kind == 'proxy':
        order = db.session.get(ProxyOrder, order_id) or abort(404)
        items = ProxyOrderItem.query.options(
            joinedload(ProxyOrderItem.product)
        ).filter_by(proxy_order_id=order_id).order_by(ProxyOrderItem.id).all()
    else:
        order = db.session.get(PolandOrder, order_id) or abort(404)
        items = PolandOrderItem.query.options(
            joinedload(PolandOrderItem.product)
        ).filter_by(poland_order_id=order_id).order_by(PolandOrderItem.id).all()

    prices = _effective_pln_from_products(
        [it.product for it in items if it.product])

    return render_template(
        'admin/warehouse/macros/_stock_order_items.html',
        kind=kind, order=order, items=items, effective_pln_prices=prices,
    )


@products_bp.route('/stock-orders', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def stock_orders():
    """Stock orders page with tabs for DO ZAMÓWIENIA, PROXY and Polska"""
    from modules.products.models import ProxyOrder, ProxyOrderItem, PolandOrder, PolandOrderItem, ProductSeries, Manufacturer
    from utils.pagination import resolve_per_page, paginate_with_choice, paginate_list

    # Get active tab from query parameter (default: do_zamowienia)
    active_tab = request.args.get('tab', 'do_zamowienia')

    # Ensure valid tab
    if active_tab not in ['do_zamowienia', 'proxy', 'polska', 'archiwum']:
        active_tab = 'do_zamowienia'

    # Initialize variables
    proxy_orders_list = []
    poland_orders_list = []
    products_to_order = []

    # Always get counts for all tabs (for badges)
    all_products_to_order = get_products_to_order()
    to_order_count = len(all_products_to_order)

    # Subquery: proxy order IDs that have at least one item linked to a Poland order
    # This correctly handles consolidated orders (multiple proxy orders → one Poland order)
    consumed_proxy_ids = db.session.query(
        ProxyOrderItem.proxy_order_id
    ).join(
        PolandOrderItem, PolandOrderItem.proxy_order_item_id == ProxyOrderItem.id
    ).distinct()

    # Proxy tab: order_type='proxy' AND no items linked to Poland orders
    proxy_count = ProxyOrder.query.filter(
        ProxyOrder.order_type == 'proxy',
        ~ProxyOrder.id.in_(consumed_proxy_ids)
    ).count()
    polska_count = PolandOrder.query.filter(PolandOrder.is_archived == False).count()
    archiwum_count = PolandOrder.query.filter(PolandOrder.is_archived == True).count()

    # Filtry, sortowanie i paginacja — wszystko po stronie serwera, bo lista
    # jest dzielona na strony (JS filtrowałby tylko widoczne wiersze).
    filters = _read_stock_order_filters()
    payment_filter = (request.args.get('payment') or '').strip()
    page = request.args.get('page', 1, type=int)
    per_page = resolve_per_page(f'stock_orders_{active_tab}', default=20)
    pagination = None
    to_order_price_map = None
    customs_counts = {}
    customs_badges = {}

    if active_tab == 'do_zamowienia':
        filtered = _filter_products_to_order(all_products_to_order, filters, payment_filter)
        # Mapa cen dla CAŁEGO przefiltrowanego zbioru — sortowanie po cenie
        # i wartości zakupu musi widzieć wszystkie pozycje, nie tylko tę stronę.
        to_order_price_map = _build_effective_pln_map(products_to_order=filtered)
        filtered = _sort_products_to_order(filtered, filters, to_order_price_map)
        pagination = paginate_list(filtered, page, per_page)
        products_to_order = pagination.items
    elif active_tab == 'proxy':
        query = _apply_stock_order_filters(
            ProxyOrder.query.filter(
                ProxyOrder.order_type == 'proxy',
                ~ProxyOrder.id.in_(consumed_proxy_ids),
            ), ProxyOrder, filters)
        query = _apply_stock_order_sort(query, ProxyOrder, filters['sort'], filters['dir'],
                                        'total_amount_pln')
        pagination = paginate_with_choice(query, page, per_page)
        proxy_orders_list = pagination.items
    else:  # polska / archiwum — ta sama tabela, różni się flagą archiwum
        query = _apply_stock_order_filters(
            PolandOrder.query.filter(PolandOrder.is_archived == (active_tab == 'archiwum')),
            PolandOrder, filters)
        customs_counts = _customs_counts(query)
        query = _apply_customs_filter(query, filters['customs'])
        query = _apply_stock_order_sort(query, PolandOrder, filters['sort'], filters['dir'],
                                        'total_amount')
        pagination = paginate_with_choice(query, page, per_page)
        poland_orders_list = pagination.items
        customs_badges = _customs_badges(poland_orders_list)

    # Get filter data for modal
    categories = Category.query.filter_by(is_active=True).order_by(Category.name).all()
    manufacturers = Manufacturer.query.filter_by(is_active=True).order_by(Manufacturer.name).all()
    suppliers = Supplier.query.filter_by(is_active=True).order_by(Supplier.name).all()
    series_list = ProductSeries.query.filter_by(is_active=True).order_by(ProductSeries.name).all()
    tags = Tag.query.order_by(Tag.name).all()

    # Build effective PLN price map: product_id -> {'pln': float, 'original': float|None, 'currency': str|None}
    # When product.purchase_price_pln is missing, convert from purchase_price using current system rate.
    # Podgląd pozycji: renderujemy pierwsze trzy na zamówienie, resztę dociąga
    # na żądanie endpoint stock_order_items. Dzięki temu strona z zamówieniem
    # na 100+ pozycji nie buduje tysięcy wierszy ani nie robi zapytania na
    # każdy produkt z osobna.
    items_preview = {}
    poland_totals = {}

    if to_order_price_map is not None:
        effective_pln_prices = to_order_price_map
    elif proxy_orders_list:
        items_preview = load_items_preview(
            ProxyOrderItem, ProxyOrderItem.proxy_order_id,
            [o.id for o in proxy_orders_list])
        effective_pln_prices = _prices_for_preview(items_preview)
    elif poland_orders_list:
        items_preview = load_items_preview(
            PolandOrderItem, PolandOrderItem.poland_order_id,
            [o.id for o in poland_orders_list],
            cost_columns=('shipping_cost', 'customs_vat_amount'))
        effective_pln_prices = _prices_for_preview(items_preview)
        poland_totals = {
            oid: poland_items_totals(dane['rows'], effective_pln_prices)
            for oid, dane in items_preview.items()
        }
    else:
        effective_pln_prices = {}

    return render_template(
        'admin/warehouse/stock_orders.html',
        active_tab=active_tab,
        proxy_orders=proxy_orders_list,
        poland_orders=poland_orders_list,
        products_to_order=products_to_order,
        to_order_count=to_order_count,
        proxy_count=proxy_count,
        polska_count=polska_count,
        archiwum_count=archiwum_count,
        categories=categories,
        manufacturers=manufacturers,
        suppliers=suppliers,
        series_list=series_list,
        tags=tags,
        effective_pln_prices=effective_pln_prices,
        pagination=pagination,
        per_page=per_page,
        filters=filters,
        payment_filter=payment_filter,
        items_preview=items_preview,
        poland_totals=poland_totals,
        items_preview_limit=ITEMS_PREVIEW_LIMIT,
        customs_counts=customs_counts,
        customs_badges=customs_badges,
    )


def _build_effective_pln_map(products_to_order=None, proxy_orders=None, poland_orders=None):
    """
    Builds a dict mapping product.id -> {
        'pln': Decimal (effective purchase price in PLN),
        'original': Decimal (original purchase_price),
        'currency': str (original currency, e.g. 'KRW'),
    }

    For products with purchase_price_pln set, that value is used directly.
    For products with purchase_price set in non-PLN currency but no purchase_price_pln,
    the value is converted on-the-fly using the current cached system exchange rate.

    Values are kept as Decimal to stay compatible with other Decimal arithmetic
    in templates (e.g. item.to_order * pln, where to_order is also a Decimal).
    """
    from decimal import Decimal, ROUND_HALF_UP
    from utils.currency import get_exchange_rate

    products_seen = {}

    def _add_product(product):
        if product is None or product.id in products_seen:
            return
        products_seen[product.id] = product

    # Materializujemy pozycje raz (items to lazy='dynamic' — każdy dostęp do
    # order.items to osobne zapytanie) i bulk-preload produktów jednym SELECT-em.
    # Dzięki temu it.product (tutaj ORAZ w szablonie) rozwiązuje się z identity
    # map sesji zamiast N+1 lazy-loadów po products.id.
    proxy_items = [it for order in (proxy_orders or []) for it in order.items]
    poland_items = [it for order in (poland_orders or []) for it in order.items]

    product_ids = {it.product_id for it in proxy_items}
    product_ids |= {it.product_id for it in poland_items}
    if product_ids:
        Product.query.filter(Product.id.in_(product_ids)).all()

    for item in (products_to_order or []):
        _add_product(item.get('product'))
    for it in proxy_items:
        _add_product(it.product)
    for it in poland_items:
        _add_product(it.product)

    rate_cache = {}

    return _effective_pln_from_products(products_seen.values(), rate_cache=rate_cache)


def _effective_pln_from_products(products, rate_cache=None):
    """
    Mapa product_id -> {'pln', 'original', 'currency'} dla podanych produktów.

    Wydzielone z _build_effective_pln_map, żeby dało się policzyć ceny dla
    produktów pobranych po ID (podgląd pozycji), bez chodzenia po order.items —
    ten dostęp był źródłem lawiny zapytań przy dużych zamówieniach.
    """
    from decimal import Decimal, ROUND_HALF_UP
    from utils.currency import get_exchange_rate

    if rate_cache is None:
        rate_cache = {}

    def _rate_for(currency):
        if currency in rate_cache:
            return rate_cache[currency]
        try:
            rate = get_exchange_rate(currency)['rate']
            rate_cache[currency] = Decimal(str(rate))
        except Exception as e:
            current_app.logger.warning(f'Cannot fetch exchange rate for {currency}: {e}')
            rate_cache[currency] = None
        return rate_cache[currency]

    cents = Decimal('0.01')
    result = {}
    for product in products:
        original = product.purchase_price  # Decimal or None
        currency = product.purchase_currency or 'PLN'

        if product.purchase_price_pln:
            pln = product.purchase_price_pln
        elif original is None:
            pln = None
        elif currency == 'PLN':
            pln = original
        else:
            rate = _rate_for(currency)
            pln = (original * rate).quantize(cents, rounding=ROUND_HALF_UP) if rate else None

        result[product.id] = {
            'pln': pln,
            'original': original,
            'currency': currency,
        }
    return result


@products_bp.route('/api/search-products', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def search_products():
    """AJAX endpoint for searching products with filters"""
    query = request.args.get('q', '').strip()
    category_id = request.args.get('category_id', type=int)
    manufacturer_id = request.args.get('manufacturer_id', type=int)
    supplier_id = request.args.get('supplier_id', type=int)
    series_id = request.args.get('series_id', type=int)
    tag_id = request.args.get('tag_id', type=int)

    # Base query - only active products
    products_query = Product.query.filter_by(is_active=True)

    # Apply search filter
    if query:
        search_conditions = [
            Product.name.ilike(f'%{query}%'),
            Product.sku.ilike(f'%{query}%'),
            Product.ean.ilike(f'%{query}%')
        ]
        # Add ID search if query is a number
        if query.isdigit():
            search_conditions.append(Product.id == int(query))

        products_query = products_query.filter(or_(*search_conditions))

    # Apply filters
    if category_id:
        products_query = products_query.filter_by(category_id=category_id)
    if manufacturer_id:
        products_query = products_query.filter_by(manufacturer_id=manufacturer_id)
    if supplier_id:
        products_query = products_query.filter_by(supplier_id=supplier_id)
    if series_id:
        products_query = products_query.filter_by(series_id=series_id)
    if tag_id:
        products_query = products_query.join(Product.tags).filter(Tag.id == tag_id)

    # Limit results
    products = products_query.limit(20).all()

    # Serialize products
    results = []
    for product in products:
        primary_image = product.primary_image
        image_url = url_for('static', filename=f'uploads/products/compressed/{primary_image.filename}') if primary_image else url_for('static', filename='img/product-placeholder.svg')

        # Calculate purchase_price_pln - if NULL and currency is PLN, use purchase_price
        purchase_price_pln = float(product.purchase_price_pln) if product.purchase_price_pln else 0
        if purchase_price_pln == 0 and product.purchase_currency == 'PLN' and product.purchase_price:
            purchase_price_pln = float(product.purchase_price)

        results.append({
            'id': product.id,
            'name': product.name,
            'sku': product.sku or 'Brak SKU',
            'ean': product.ean or '',
            'image_url': image_url,
            'purchase_price': float(product.purchase_price) if product.purchase_price else 0,
            'purchase_currency': product.purchase_currency,
            'purchase_price_pln': purchase_price_pln,
            'supplier_id': product.supplier_id,
            'supplier_name': product.supplier.name if product.supplier else 'Brak dostawcy',
            'quantity': product.quantity
        })

    return jsonify(results)


@products_bp.route('/api/create-stock-orders', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def create_stock_orders():
    """Create multiple proxy orders (one per product)"""
    try:
        data = request.get_json()
        order_type = data.get('order_type', 'proxy')
        products = data.get('products', [])

        if not products:
            return jsonify({'success': False, 'error': 'Brak produktów w zamówieniu'}), 400

        orders_created = 0
        created_proxy_orders = []

        for product_data in products:
            product_id = product_data.get('product_id')
            quantity = product_data.get('quantity', 1)
            unit_price = product_data.get('unit_price', 0)
            currency = product_data.get('currency', 'PLN')

            product = db.session.get(Product, product_id)
            if not product:
                continue

            order_number = generate_proxy_order_number()

            total_price = unit_price * quantity

            proxy_order = ProxyOrder(
                order_number=order_number,
                order_type=order_type,
                supplier_id=product.supplier_id,
                status='zamowiono',
                total_amount=total_price,
                currency='PLN',
                total_amount_pln=total_price,
                notes=f'Automatycznie utworzone zamówienie dla produktu: {product.name}'
            )

            db.session.add(proxy_order)
            db.session.flush()

            proxy_order_item = ProxyOrderItem(
                proxy_order_id=proxy_order.id,
                product_id=product_id,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price
            )

            db.session.add(proxy_order_item)
            orders_created += 1
            created_proxy_orders.append(proxy_order)

        db.session.commit()

        from utils.supplier_order_state import dispatch_supplier_ordered_notifications
        for po in created_proxy_orders:
            dispatch_supplier_ordered_notifications(po)

        log_activity(
            user=current_user,
            action='proxy_orders_created',
            entity_type='proxy_order',
            new_value={'orders_created': orders_created}
        )

        return jsonify({
            'success': True,
            'orders_created': orders_created,
            'message': f'Utworzono {orders_created} zamówień'
        })

    except Exception as e:
        db.session.rollback()
        print(f"Error creating proxy orders: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/api/create-stock-orders-from-aggregation', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def create_stock_orders_from_aggregation():
    """Create proxy orders from aggregated customer orders (DO ZAMÓWIENIA tab)"""
    try:
        data = request.get_json()
        order_type = data.get('order_type', 'proxy')
        products = data.get('products', [])

        if not products:
            return jsonify({'success': False, 'error': 'Brak produktów w zamówieniu'}), 400

        orders_created = 0
        created_proxy_orders = []

        for product_data in products:
            product_id = product_data.get('product_id')
            supplier_id = product_data.get('supplier_id')
            quantity = product_data.get('quantity', 1)
            unit_price = product_data.get('unit_price', 0)

            product = db.session.get(Product, product_id)
            if not product:
                continue

            final_supplier_id = supplier_id if supplier_id else product.supplier_id

            order_number = generate_proxy_order_number()

            total_price = unit_price * quantity

            proxy_order = ProxyOrder(
                order_number=order_number,
                order_type=order_type,
                supplier_id=final_supplier_id,
                status='zamowiono',
                total_amount=total_price,
                currency='PLN',
                total_amount_pln=total_price,
                notes=f'Zamówienie z agregacji zamówień klientów - {product.name}'
            )

            db.session.add(proxy_order)
            db.session.flush()

            proxy_order_item = ProxyOrderItem(
                proxy_order_id=proxy_order.id,
                product_id=product_id,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price,
                selected_size=product_data.get('selected_size')
            )

            db.session.add(proxy_order_item)
            orders_created += 1
            created_proxy_orders.append(proxy_order)

        db.session.commit()

        from utils.supplier_order_state import dispatch_supplier_ordered_notifications
        for po in created_proxy_orders:
            dispatch_supplier_ordered_notifications(po)

        log_activity(
            user=current_user,
            action='proxy_orders_created_from_aggregation',
            entity_type='proxy_order',
            new_value={'orders_created': orders_created}
        )

        return jsonify({
            'success': True,
            'orders_created': orders_created,
            'message': f'Utworzono {orders_created} zamówień'
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error creating proxy orders from aggregation: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/api/create-group-proxy-order', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def create_group_proxy_order():
    """
    Tworzy grupowe zamówienie.
    order_type='proxy' (payment_stages=4) → proxy_orders, status='zamowiono'
    order_type='polska' (payment_stages=3) → proxy_orders + poland_orders, status='zamowione'
    """
    try:
        data = request.get_json()
        products_data = data.get('products', [])
        order_type = data.get('order_type', 'proxy')
        note = data.get('note', '').strip()

        if not products_data:
            return jsonify({'success': False, 'error': 'Brak produktów'}), 400

        # Always create a proxy order first
        proxy_order_number = generate_proxy_order_number()

        proxy_order = ProxyOrder(
            order_number=proxy_order_number,
            order_type=order_type,
            status='zamowiono',
            total_amount=0,
            currency='PLN',
            total_amount_pln=0,
            notes=note if note else f'Zamówienie grupowe ({len(products_data)} produktów)'
        )
        db.session.add(proxy_order)
        db.session.flush()

        total_amount_pln = 0
        proxy_items = []
        for item_data in products_data:
            product = db.session.get(Product, item_data.get('product_id'))
            if not product:
                continue

            quantity = item_data.get('quantity', 1)
            unit_price = item_data.get('unit_price', 0)
            total_price = quantity * unit_price

            proxy_order_item = ProxyOrderItem(
                proxy_order_id=proxy_order.id,
                product_id=product.id,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price,
                selected_size=item_data.get('selected_size')
            )
            db.session.add(proxy_order_item)
            db.session.flush()
            proxy_items.append(proxy_order_item)
            total_amount_pln += total_price

        proxy_order.total_amount = total_amount_pln
        proxy_order.total_amount_pln = total_amount_pln

        first_supplier_id = products_data[0].get('supplier_id') if products_data else None
        if first_supplier_id:
            proxy_order.supplier_id = first_supplier_id

        result_order_number = proxy_order_number
        result_tab = 'proxy'

        # For polska type, also create a PolandOrder linked to this proxy order
        if order_type == 'polska':
            poland_order_number = generate_poland_order_number()

            poland_order = PolandOrder(
                order_number=poland_order_number,
                proxy_order_id=proxy_order.id,
                status='zamowione',
                total_amount=total_amount_pln,
                notes=note if note else None,
            )
            db.session.add(poland_order)
            db.session.flush()

            for proxy_item in proxy_items:
                poland_item = PolandOrderItem(
                    poland_order_id=poland_order.id,
                    proxy_order_item_id=proxy_item.id,
                    product_id=proxy_item.product_id,
                    quantity=proxy_item.quantity,
                    selected_size=proxy_item.selected_size,
                )
                db.session.add(poland_item)
                db.session.flush()

                for allocated_order_id, allocated_qty in _allocate_batch_units_to_orders(poland_item):
                    db.session.add(PolandOrderItemOrder(
                        poland_order_item_id=poland_item.id,
                        order_id=allocated_order_id,
                        quantity=allocated_qty,
                    ))

            result_order_number = poland_order_number
            result_tab = 'polska'

            # Automatyczna zmiana statusu zamówień klientów na 'w_drodze_polska'
            _update_client_orders_on_polska_ordered()

        db.session.commit()

        # Powiadomienia: zamówienie u dostawcy (proxy) — tylko dla typu 'proxy'.
        # Dla 'polska' główny status klienta zmienia się od razu na 'w_drodze_polska',
        # więc ikona "zamówiono u dostawcy" nie jest potrzebna.
        if order_type == 'proxy':
            from utils.supplier_order_state import dispatch_supplier_ordered_notifications
            dispatch_supplier_ordered_notifications(proxy_order)

        log_activity(
            user=current_user,
            action='group_proxy_order_created',
            entity_type='proxy_order',
            entity_id=proxy_order.id,
            new_value={'order_number': result_order_number, 'tab': result_tab}
        )

        return jsonify({
            'success': True,
            'order_number': result_order_number,
            'order_id': proxy_order.id,
            'tab': result_tab
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error creating group proxy order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


def _wymagane_sztuki(order):
    """Ile sztuk którego produktu musi dojechać, żeby zamówienie było kompletne.

    Bez gratisów — nie są osobno zamawiane u dostawcy (patrz get_products_to_order),
    więc czekanie na nie blokowałoby status na zawsze.
    """
    from modules.orders.models import OrderItem

    wymagane = {}
    for item in OrderItem.query.filter_by(order_id=order.id).all():
        qty = 0 if item.is_bonus else _client_item_qty(item)
        if qty > 0:
            wymagane[item.product_id] = wymagane.get(item.product_id, 0) + qty
    return wymagane


def _sztuki_w_paczkach_pl(client_orders, statusy=None):
    """{(order_id, product_id): sztuki} przypięte do paczek do Polski o tych statusach
    (None = każda nieanulowana). Liczą się przypięcia konkretnego zamówienia, a nie
    wspólna pula: sztuki z paczki, która już dotarła, należą do kogoś innego.
    """
    from modules.products.models import PolandOrder, PolandOrderItem, PolandOrderItemOrder
    from sqlalchemy import func

    ids = [o.id for o in client_orders]
    if not ids:
        return {}
    db.session.flush()
    warunek = (PolandOrder.status != 'anulowane' if statusy is None
               else PolandOrder.status.in_(statusy))
    wiersze = (
        db.session.query(PolandOrderItemOrder.order_id, PolandOrderItem.product_id,
                         func.sum(PolandOrderItemOrder.quantity))
        .join(PolandOrderItem, PolandOrderItem.id == PolandOrderItemOrder.poland_order_item_id)
        .join(PolandOrder, PolandOrder.id == PolandOrderItem.poland_order_id)
        .filter(PolandOrderItemOrder.order_id.in_(ids), warunek)
        .group_by(PolandOrderItemOrder.order_id, PolandOrderItem.product_id)
        .all()
    )
    return {(order_id, product_id): int(ile or 0) for order_id, product_id, ile in wiersze}


def _sztuki_dostarczone_do_proxy(client_orders, proxy_order_type):
    """{(order_id, product_id): sztuki} z partii, które dotarły do proxy.

    Partie nie mają przypięć do zamówień, więc układamy je w tę samą kolejkę FIFO,
    z której przypięcia powstają: sztuki partii (wg daty) naprzeciw sztuk klientów
    (wg daty zamówienia). Partia nieoznaczona jako dostarczona zajmuje w kolejce
    swoje miejsce — nie zjada sztuk z następnej.
    """
    from modules.orders.models import Order, OrderItem, fifo_order_by
    from modules.products.models import ProxyOrder, ProxyOrderItem

    ids = {o.id for o in client_orders}
    if not ids:
        return {}
    db.session.flush()

    # Kolejka partii: {product_id: [(początek, koniec)]} tylko dla dostarczonych
    dostarczone, koniec_partii = {}, {}
    partie = (
        db.session.query(ProxyOrderItem.product_id, ProxyOrderItem.quantity,
                         ProxyOrder.status, ProxyOrder.order_type)
        .join(ProxyOrder, ProxyOrder.id == ProxyOrderItem.proxy_order_id)
        .filter(ProxyOrder.status != 'anulowane')
        .order_by(ProxyOrder.created_at.asc(), ProxyOrder.id.asc(), ProxyOrderItem.id.asc())
        .all()
    )
    for product_id, qty, status, order_type in partie:
        poczatek = koniec_partii.get(product_id, 0)
        koniec_partii[product_id] = poczatek + (qty or 0)
        if status == 'dostarczone_do_proxy' and order_type == proxy_order_type:
            dostarczone.setdefault(product_id, []).append((poczatek, koniec_partii[product_id]))
    if not dostarczone:
        return {}

    pozycje = (
        db.session.query(OrderItem)
        .join(Order, Order.id == OrderItem.order_id)
        .filter(Order.offer_page_id.isnot(None), Order.status != 'anulowane',
                OrderItem.product_id.in_(list(dostarczone)), OrderItem.is_bonus.isnot(True))
        .order_by(*fifo_order_by(), OrderItem.id.asc())
        .all()
    )
    wynik, koniec_klientow = {}, {}
    for item in pozycje:
        qty = _client_item_qty(item)
        poczatek = koniec_klientow.get(item.product_id, 0)
        koniec = koniec_klientow[item.product_id] = poczatek + qty
        if item.order_id not in ids:
            continue
        klucz = (item.order_id, item.product_id)
        wynik[klucz] = wynik.get(klucz, 0) + sum(
            max(0, min(koniec, do) - max(poczatek, od))
            for od, do in dostarczone[item.product_id])
    return wynik


def _apply_coverage_status_update(sztuki, client_orders, new_status, notify=True):
    """Zmienia status zamówień, których WSZYSTKIE sztuki są na miejscu.

    `sztuki`: {(order_id, product_id): ile sztuk TEGO zamówienia doszło do etapu} —
    z `_sztuki_w_paczkach_pl` albo `_sztuki_dostarczone_do_proxy`. Klientka dostaje
    maila i push; notify=False wyłącza je (podgląd w komendzie naprawczej).
    """
    if not sztuki:
        return 0

    email_queue = []
    for order in client_orders:
        wymagane = _wymagane_sztuki(order)
        all_covered = bool(wymagane) and all(
            sztuki.get((order.id, product_id), 0) >= ile
            for product_id, ile in wymagane.items())
        if all_covered:
            old_status = order.status
            old_status_name = order.status_display_name
            order.status = new_status
            # Expire cached status_rel so status_display_name returns the new name
            db.session.expire(order, ['status_rel'])

            # Log auto status change (inline, bez commit - caller commituje)
            from modules.admin.models import ActivityLog
            import json as _json
            try:
                from flask import request as _req
                _ip = _req.remote_addr if _req else None
                _ua = _req.headers.get('User-Agent', '')[:500] if _req else None
            except RuntimeError:
                _ip, _ua = None, None
            db.session.add(ActivityLog(
                action='order_status_auto_updated',
                entity_type='order',
                entity_id=order.id,
                old_value=_json.dumps({'status': old_status}),
                new_value=_json.dumps({'status': new_status}),
                ip_address=_ip,
                user_agent=_ua,
            ))

            if order.customer_email:
                email_queue.append({
                    'order': order,
                    'old_status': old_status_name,
                })

    # Emaile wysylane po uzyciu (caller robi commit, wiec status_display_name bedzie aktualny)
    emails_sent = 0
    if email_queue and notify:
        from utils.email_manager import EmailManager
        from utils.push_manager import PushManager
        # Flush zeby order.status_display_name zwrocil nowa nazwe
        db.session.flush()
        for data in email_queue:
            try:
                EmailManager.notify_status_change(
                    data['order'],
                    data['old_status'],
                    data['order'].status_display_name
                )
                PushManager.notify_status_change(
                    data['order'],
                    data['old_status'],
                    data['order'].status_display_name
                )
                emails_sent += 1
            except Exception as e:
                current_app.logger.error(f"Failed to send status email for order {data['order'].id}: {e}")

    return emails_sent


def _update_client_orders_on_polska_ordered(notify=True):
    """
    Gdy produkty trafiają do zakładki Polska (PolandOrder), zmień status zamówień klientów na 'w_drodze_polska'.
    Warunek: wszystkie sztuki zamówienia są przypięte do nieanulowanych paczek.
    Obsługuje oba typy:
    - payment_stages=3 (polska): statusy 'nowe'/'oczekujace' → 'w_drodze_polska'
    - payment_stages=4 (proxy→polska): 'oczekujace'/'dostarczone_proxy' → 'w_drodze_polska',
      a pre-order także z 'nowe'
    """
    from modules.orders.models import Order
    from sqlalchemy import or_, and_

    client_orders = Order.query.filter(
        Order.offer_page_id.isnot(None),
        or_(
            and_(Order.payment_stages == 3, Order.status.in_(['nowe', 'oczekujace'])),
            # 'oczekujace': zamówienie mogło nie przejść etapu dostarczone_proxy
            # (np. proxy order nigdy nie oznaczony jako dostarczony) — kaskada nadrabia
            and_(Order.payment_stages == 4, Order.status.in_(['oczekujace', 'dostarczone_proxy'])),
            # Pre-order startuje z 'nowe' i nie przechodzi przez 'oczekujace'
            and_(Order.order_type == 'pre_order', Order.payment_stages == 4,
                 Order.status == 'nowe'),
        )
    ).all()

    return _apply_coverage_status_update(
        _sztuki_w_paczkach_pl(client_orders), client_orders, 'w_drodze_polska', notify=notify)


def _update_client_orders_if_fully_delivered(proxy_order_type, notify=True):
    """
    Sprawdź czy zamówienia klientów mają wszystkie produkty dostarczone do proxy.
    Mapowanie: proxy order type 'polska' → payment_stages=3, 'proxy' → payment_stages=4.
    Warunek: wszystkie sztuki zamówienia są w partiach, które dotarły do proxy.
    """
    from modules.orders.models import Order
    from sqlalchemy import or_, and_

    ORDER_TYPE_TO_STAGES = {'polska': 3, 'proxy': 4}
    target_stages = ORDER_TYPE_TO_STAGES.get(proxy_order_type)
    if not target_stages:
        return 0

    client_orders = Order.query.filter(
        Order.payment_stages == target_stages,
        or_(
            and_(Order.order_type == 'pre_order', Order.status.in_(['nowe', 'oczekujace'])),
            and_(Order.order_type.in_(['on_hand', 'exclusive']), Order.status == 'oczekujace'),
        )
    ).all()

    return _apply_coverage_status_update(
        _sztuki_dostarczone_do_proxy(client_orders, proxy_order_type),
        client_orders, 'dostarczone_proxy', notify=notify)


def _update_client_orders_on_customs(notify=True):
    """
    Gdy zamówienie Poland przechodzi na 'urzad_celny', zmień status zamówień klientów
    których produkty są w tej paczce na 'urzad_celny'.
    Analogicznie do _update_client_orders_on_gom_delivery.
    """
    from modules.orders.models import Order
    from sqlalchemy import or_, and_

    client_orders = Order.query.filter(
        or_(
            # Pre-order: include 'nowe' (pre-orders start with 'nowe', not 'oczekujace')
            and_(Order.order_type == 'pre_order', Order.payment_stages == 3, Order.status.in_(['nowe', 'oczekujace', 'w_drodze_polska'])),
            and_(Order.order_type == 'pre_order', Order.payment_stages == 4, Order.status.in_(['nowe', 'oczekujace', 'dostarczone_proxy', 'w_drodze_polska'])),
            # Exclusive/on_hand: normal flow (no 'nowe')
            and_(Order.order_type.in_(['on_hand', 'exclusive']), Order.payment_stages == 3, Order.status.in_(['oczekujace', 'w_drodze_polska'])),
            # 'oczekujace' dla stages=4: kaskada nadrabia pominięty etap dostarczone_proxy
            and_(Order.order_type.in_(['on_hand', 'exclusive']), Order.payment_stages == 4, Order.status.in_(['oczekujace', 'dostarczone_proxy', 'w_drodze_polska'])),
        )
    ).all()

    return _apply_coverage_status_update(
        _sztuki_w_paczkach_pl(client_orders, ('urzad_celny',)),
        client_orders, 'urzad_celny', notify=notify)


def _update_client_orders_on_gom_delivery(notify=True):
    """
    Sprawdź czy zamówienia klientów mają wszystkie produkty dostarczone do GOM.
    Warunek: wszystkie sztuki zamówienia są przypięte do paczek, które dotarły.
    """
    from modules.orders.models import Order
    from sqlalchemy import or_, and_

    client_orders = Order.query.filter(
        or_(
            # Pre-order: include 'nowe'
            and_(Order.order_type == 'pre_order', Order.payment_stages == 3, Order.status.in_(['nowe', 'oczekujace', 'w_drodze_polska', 'urzad_celny'])),
            and_(Order.order_type == 'pre_order', Order.payment_stages == 4, Order.status.in_(['nowe', 'oczekujace', 'dostarczone_proxy', 'w_drodze_polska', 'urzad_celny'])),
            # Exclusive/on_hand: normal flow
            and_(Order.order_type.in_(['on_hand', 'exclusive']), Order.payment_stages == 3, Order.status.in_(['oczekujace', 'w_drodze_polska', 'urzad_celny'])),
            # 'oczekujace' dla stages=4: kaskada nadrabia pominięty etap dostarczone_proxy
            and_(Order.order_type.in_(['on_hand', 'exclusive']), Order.payment_stages == 4, Order.status.in_(['oczekujace', 'dostarczone_proxy', 'w_drodze_polska', 'urzad_celny'])),
        )
    ).all()

    return _apply_coverage_status_update(
        _sztuki_w_paczkach_pl(client_orders, ('dostarczone_gom',)),
        client_orders, 'dostarczone_gom', notify=notify)


@products_bp.route('/proxy-orders/<int:order_id>/status', methods=['PUT'])
@login_required
@role_required('admin', 'mod')
def update_proxy_order_status(order_id):
    """Update proxy order status"""
    from modules.orders.models import Order
    try:
        data = request.get_json()
        new_status = data.get('status')

        valid_statuses = ['zamowiono', 'dostarczone_do_proxy', 'anulowane']
        if new_status not in valid_statuses:
            return jsonify({'success': False, 'error': 'Nieprawidłowy status'}), 400

        proxy_order = ProxyOrder.query.get_or_404(order_id)
        old_status = proxy_order.status

        proxy_order.status = new_status

        # Gdy status zmienia się na 'dostarczone_do_proxy', sprawdź zamówienia klientów
        emails_sent = 0
        if new_status == 'dostarczone_do_proxy' and old_status != 'dostarczone_do_proxy':
            emails_sent = _update_client_orders_if_fully_delivered(proxy_order.order_type) or 0

        db.session.commit()

        # Powiadomienia o zamówieniu/anulowaniu u dostawcy
        from utils.supplier_order_state import (
            dispatch_supplier_ordered_notifications,
            dispatch_supplier_cancelled_notifications,
        )
        if new_status == 'zamowiono' and old_status != 'zamowiono':
            dispatch_supplier_ordered_notifications(proxy_order)
        elif new_status == 'anulowane' and old_status == 'zamowiono':
            dispatch_supplier_cancelled_notifications(proxy_order)

        log_activity(
            user=current_user,
            action='proxy_order_status_change',
            entity_type='proxy_order',
            entity_id=proxy_order.id,
            old_value={'status': old_status},
            new_value={'status': new_status, 'order_number': proxy_order.order_number}
        )

        return jsonify({
            'success': True,
            'new_status': new_status,
            'message': f'Status zamówienia {proxy_order.order_number} zmieniony z {old_status} na {new_status}',
            'emails_sent': emails_sent
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("Error updating proxy order status")
        sentry_sdk.capture_exception(e)
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/proxy-orders/<int:id>/delete', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_stock_order(id):
    """Delete proxy order (admin only)"""
    try:
        proxy_order = ProxyOrder.query.get_or_404(id)
        order_number = proxy_order.order_number

        db.session.delete(proxy_order)
        db.session.commit()

        log_activity(
            user=current_user,
            action='proxy_order_deleted',
            entity_type='proxy_order',
            entity_id=id,
            old_value={'order_number': order_number}
        )

        return jsonify({
            'success': True,
            'message': f'Zamówienie {order_number} zostało usunięte'
        })
    except Exception as e:
        db.session.rollback()
        print(f"Error deleting proxy order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/poland-orders/<int:order_id>/status', methods=['PUT'])
@login_required
@role_required('admin', 'mod')
def update_poland_order_status(order_id):
    """Update Poland order status"""
    from modules.orders.models import Order
    try:
        data = request.get_json()
        new_status = data.get('status')

        valid_statuses = ['zamowione', 'urzad_celny', 'dostarczone_gom', 'anulowane']
        if new_status not in valid_statuses:
            return jsonify({'success': False, 'error': 'Nieprawidłowy status'}), 400

        poland_order = PolandOrder.query.get_or_404(order_id)
        old_status = poland_order.status

        poland_order.status = new_status

        # Anulowanie (lub wznowienie) partii zmienia kolejkę — odśwież przypięcia.
        # PRZED statusami niżej, bo te liczą się właśnie z przypięć.
        if (new_status == 'anulowane') != (old_status == 'anulowane'):
            from modules.products.poland_links import odswiez_przypiecia_produktow, PROG_PRZYPIEC
            if (new_status == 'anulowane' and poland_order.created_at
                    and poland_order.created_at >= PROG_PRZYPIEC):
                # anulowana partia wypada z kolejki — jej przypięcia znikają
                PolandOrderItemOrder.query.filter(
                    PolandOrderItemOrder.poland_order_item_id.in_([i.id for i in poland_order.items])
                ).delete(synchronize_session='fetch')
            db.session.flush()
            odswiez_przypiecia_produktow({i.product_id for i in poland_order.items if i.product_id})

        # Gdy status zmienia się na 'urzad_celny', zaktualizuj zamówienia klientów
        emails_sent = 0
        if new_status == 'urzad_celny' and old_status != 'urzad_celny':
            emails_sent = _update_client_orders_on_customs() or 0

        # Gdy status zmienia się na 'dostarczone_gom', sprawdź zamówienia klientów
        if new_status == 'dostarczone_gom' and old_status != 'dostarczone_gom':
            emails_sent = _update_client_orders_on_gom_delivery() or 0

        db.session.commit()

        log_activity(
            user=current_user,
            action='poland_order_status_change',
            entity_type='poland_order',
            entity_id=poland_order.id,
            old_value={'status': old_status},
            new_value={'status': new_status, 'order_number': poland_order.order_number}
        )

        return jsonify({
            'success': True,
            'new_status': new_status,
            'message': f'Status zamówienia {poland_order.order_number} zmieniony z {old_status} na {new_status}',
            'emails_sent': emails_sent
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating Poland order status: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/poland-orders/<int:id>/delete', methods=['DELETE'])
@login_required
@role_required('admin')
def delete_poland_order(id):
    """Delete Poland order (admin only)"""
    try:
        poland_order = PolandOrder.query.get_or_404(id)
        poland_order_number = poland_order.order_number
        proxy_order = poland_order.proxy_order

        # Cofnij koszty na zamówieniach klientów (jeśli klient nie zapłacił jeszcze)
        affected_order_ids = set()
        for item in poland_order.items:
            if item.order_id:
                affected_order_ids.add(item.order_id)

        if affected_order_ids:
            from modules.orders.models import Order
            for order_id in affected_order_ids:
                client_order = db.session.get(Order, order_id)
                if not client_order:
                    continue
                # Reset proxy_shipping_cost jeśli klient nie wgrał potwierdzenia (none/rejected)
                if client_order.stage_2_status in (None, 'none', 'rejected') and client_order.stage_2_paid <= 0:
                    client_order.proxy_shipping_cost = 0
                # Reset customs_vat_sale_cost jeśli klient nie wgrał potwierdzenia (none/rejected)
                if client_order.stage_3_status in ('none', 'rejected') and client_order.stage_3_paid <= 0:
                    client_order.customs_vat_sale_cost = 0

        produkty_partii = {i.product_id for i in poland_order.items if i.product_id}
        db.session.delete(poland_order)
        db.session.flush()

        from modules.products.poland_links import odswiez_przypiecia_produktow
        odswiez_przypiecia_produktow(produkty_partii)

        if proxy_order:
            if proxy_order.order_type == 'polska':
                # Zamówienie złożone bezpośrednio jako polska — usuń też ProxyOrder
                db.session.delete(proxy_order)
                message = f'Zamówienie {poland_order.order_number} zostało usunięte.'
            else:
                # Zamówienie przeniesione z Proxy — wyczyść shipping i zwróć do Proxy
                proxy_order.shipping_cost_total = 0
                proxy_order.shipping_cost_declared = 0
                proxy_order.shipping_cost_difference = 0
                for item in proxy_order.items:
                    item.shipping_cost_per_item = 0
                    item.shipping_cost_total = 0
                message = f'Zamówienie {poland_order.order_number} usunięte. Zamówienie proxy wróciło do zakładki Proxy.'
        else:
            message = f'Zamówienie {poland_order.order_number} zostało usunięte.'

        db.session.commit()

        log_activity(
            user=current_user,
            action='poland_order_deleted',
            entity_type='poland_order',
            entity_id=id,
            old_value={'order_number': poland_order_number}
        )

        return jsonify({
            'success': True,
            'message': message
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting Poland order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


def _kwota_z_okna(surowa, nazwa_pola):
    """Kwota z formularza → Decimal(2 miejsca). Podnosi ValueError z polskim komunikatem."""
    from decimal import Decimal, InvalidOperation

    if surowa in (None, ''):
        return Decimal('0.00')
    try:
        wartosc = Decimal(str(surowa))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f'Nieprawidłowa kwota: {nazwa_pola}.')
    if wartosc < 0:
        raise ValueError(f'Nieprawidłowa kwota: {nazwa_pola}.')
    return wartosc.quantize(Decimal('0.01'))


@products_bp.route('/api/poland-orders/<int:id>/split-preview', methods=['GET'])
@login_required
@role_required('admin')
def poland_order_split_preview(id):
    """Dane do okna podziału partii: pozycje z ilościami i bieżące kwoty ewidencyjne."""
    from decimal import Decimal
    from sqlalchemy.orm import joinedload

    partia = PolandOrder.query.get_or_404(id)
    items = (
        PolandOrderItem.query
        .options(joinedload(PolandOrderItem.product))
        .filter_by(poland_order_id=partia.id)
        .order_by(PolandOrderItem.id)
        .all()
    )

    pozycje = []
    for item in items:
        product = item.product
        cena = (Decimal(str(product.purchase_price_pln or product.purchase_price or 0))
                if product else Decimal('0'))
        pozycje.append({
            'id': item.id,
            'nazwa': product.name if product else '(produkt usunięty)',
            'rozmiar': item.selected_size,
            'ilosc': item.quantity,
            'wartosc_zakupu': float(cena * item.quantity),
        })

    return jsonify({
        'success': True,
        'numer': partia.order_number,
        'status': partia.status,
        'shipping_cost': float(partia.shipping_cost or 0),
        'customs_cost': float(partia.customs_cost or 0),
        'pozycje': pozycje,
    })


@products_bp.route('/api/poland-orders/<int:id>/split', methods=['POST'])
@login_required
@role_required('admin')
def split_poland_order(id):
    """Wydziela wskazane pozycje partii do nowej partii z własnym rodzicem (ProxyOrder).

    Świadomie NIE woła przeliczników kosztów klientów ani powiadomień: stawki za
    sztukę, kwoty cła i przypisania sztuk (PolandOrderItemOrder) jadą razem z
    pozycją, więc u klientów nic się nie zmienia.
    """
    from decimal import Decimal

    try:
        partia = PolandOrder.query.get_or_404(id)

        if partia.status == 'anulowane':
            return jsonify({'success': False,
                            'error': 'Nie można dzielić anulowanej partii.'}), 400

        data = request.get_json() or {}
        item_ids = data.get('item_ids') or []
        if not item_ids:
            return jsonify({'success': False,
                            'error': 'Zaznacz przynajmniej jedną pozycję do wydzielenia.'}), 400

        wszystkie = list(partia.items)
        id_w_partii = {it.id for it in wszystkie}
        try:
            zaznaczone_id = {int(i) for i in item_ids}
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'Nieprawidłowa lista pozycji.'}), 400

        if not zaznaczone_id <= id_w_partii:
            return jsonify({'success': False,
                            'error': 'Te pozycje nie są już w tej partii — odśwież stronę.'}), 409

        if zaznaczone_id == id_w_partii:
            return jsonify({'success': False,
                            'error': 'W partii musi zostać przynajmniej jedna pozycja.'}), 400

        try:
            wysylka_stara = _kwota_z_okna(data.get('shipping_cost_stara'), 'wysyłka starej partii')
            wysylka_nowa = _kwota_z_okna(data.get('shipping_cost_nowa'), 'wysyłka nowej partii')
            clo_stare = _kwota_z_okna(data.get('customs_cost_stara'), 'cło starej partii')
            clo_nowe = _kwota_z_okna(data.get('customs_cost_nowa'), 'cło nowej partii')
        except ValueError as blad:
            return jsonify({'success': False, 'error': str(blad)}), 400

        rodzic = partia.proxy_order
        nowy_rodzic = ProxyOrder(
            order_number=generate_proxy_order_number(),
            order_type=rodzic.order_type,
            supplier_id=rodzic.supplier_id,
            status=rodzic.status,
            currency=rodzic.currency,
            notes=f'Wydzielone z {rodzic.order_number} przy podziale partii {partia.order_number}',
        )
        db.session.add(nowy_rodzic)
        db.session.flush()

        nowy_numer = (generate_proxy_to_poland_number()
                      if partia.order_number.startswith('PRX/PL/')
                      else generate_poland_order_number())

        nowa_partia = PolandOrder(
            order_number=nowy_numer,
            proxy_order_id=nowy_rodzic.id,
            status=partia.status,
            payment_deadline=partia.payment_deadline,
            customs_payment_deadline=partia.customs_payment_deadline,
            shipping_cost=wysylka_nowa,
            customs_cost=clo_nowe,
        )
        # Kolejka FIFO (_allocate_product_shipping_fifo) idzie po created_at — nowa
        # partia MUSI stanąć w miejscu oryginału, inaczej najbliższe przeliczenie
        # przetasuje sztuki między partiami i zmieni klientom kwoty.
        nowa_partia.created_at = partia.created_at
        db.session.add(nowa_partia)
        db.session.flush()

        przeniesione = []
        for item in wszystkie:
            if item.id not in zaznaczone_id:
                continue
            proxy_item = item.proxy_order_item
            if proxy_item is not None:
                proxy_item.proxy_order_id = nowy_rodzic.id
            item.poland_order_id = nowa_partia.id
            przeniesione.append({
                'poland_order_item_id': item.id,
                'product_id': item.product_id,
                'quantity': item.quantity,
            })

        partia.shipping_cost = wysylka_stara
        partia.customs_cost = clo_stare

        db.session.flush()
        db.session.refresh(partia)
        db.session.refresh(nowa_partia)

        _przelicz_sumy_partii(partia)
        _przelicz_sumy_partii(nowa_partia)

        # Sumy na rodzicach — ten sam układ co przy zakładaniu partii:
        # zadeklarowana = suma pozycji, total = kwota wpisana dla przesyłki.
        for rodzic_partii, partia_rodzica in ((rodzic, partia), (nowy_rodzic, nowa_partia)):
            zadeklarowana = sum(
                (Decimal(str(it.shipping_cost or 0)) for it in partia_rodzica.items),
                Decimal('0'),
            )
            faktyczna = Decimal(str(partia_rodzica.shipping_cost or 0))
            rodzic_partii.shipping_cost_declared = zadeklarowana
            rodzic_partii.shipping_cost_total = faktyczna
            rodzic_partii.shipping_cost_difference = faktyczna - zadeklarowana

        # Nowa partia stoi w kolejce w miejscu oryginału — odśwież przypięcia
        from modules.products.poland_links import odswiez_przypiecia_produktow
        odswiez_przypiecia_produktow({p['product_id'] for p in przeniesione if p['product_id']})

        db.session.commit()

        log_activity(
            user=current_user,
            action='poland_order_split',
            entity_type='poland_order',
            entity_id=partia.id,
            old_value={'order_number': partia.order_number,
                       'shipping_cost': float(wysylka_stara),
                       'customs_cost': float(clo_stare)},
            new_value={'order_number': nowa_partia.order_number,
                       'poland_order_id': nowa_partia.id,
                       'shipping_cost': float(wysylka_nowa),
                       'customs_cost': float(clo_nowe),
                       'pozycje': przeniesione},
        )

        return jsonify({
            'success': True,
            'nowy_numer': nowa_partia.order_number,
            'nowa_partia_id': nowa_partia.id,
            'message': (f'Utworzono partię {nowa_partia.order_number} z {len(przeniesione)} '
                        f'pozycjami wydzielonymi z {partia.order_number}'),
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error splitting Poland order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/poland-orders/bulk-archive', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def bulk_archive_poland_orders():
    """Bulk archive/unarchive Poland orders"""
    try:
        data = request.get_json()
        order_ids = data.get('order_ids', [])
        archive = data.get('archive', True)

        if not order_ids:
            return jsonify({'success': False, 'error': 'Brak zamówień do przetworzenia'}), 400

        updated = PolandOrder.query.filter(PolandOrder.id.in_(order_ids)).update(
            {'is_archived': archive}, synchronize_session='fetch'
        )
        db.session.commit()

        log_activity(
            user=current_user,
            action='poland_orders_archived' if archive else 'poland_orders_unarchived',
            entity_type='poland_order',
            new_value={'order_ids': order_ids, 'count': updated}
        )

        action = 'zarchiwizowano' if archive else 'przywrócono z archiwum'
        return jsonify({
            'success': True,
            'message': f'Pomyślnie {action} {updated} zamówień',
            'updated_count': updated
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error archiving Poland orders: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/proxy-orders/<int:id>/move', methods=['PUT'])
@login_required
@role_required('admin', 'mod')
def move_stock_order(id):
    """Move proxy order between PROXY and POLSKA tabs (change order_type)"""
    try:
        data = request.get_json()
        new_order_type = data.get('order_type')

        if new_order_type not in ['proxy', 'polska']:
            return jsonify({'success': False, 'error': 'Nieprawidłowy typ zamówienia'}), 400

        proxy_order = ProxyOrder.query.get_or_404(id)
        old_order_type = proxy_order.order_type

        if old_order_type != new_order_type:
            proxy_order.order_type = new_order_type
            db.session.commit()

            log_activity(
                user=current_user,
                action='proxy_order_moved',
                entity_type='proxy_order',
                entity_id=proxy_order.id,
                old_value={'order_type': old_order_type},
                new_value={'order_type': new_order_type, 'order_number': proxy_order.order_number}
            )

        return jsonify({
            'success': True,
            'order_id': id,
            'new_order_type': new_order_type,
            'message': f'Zamówienie przeniesione do {new_order_type.upper()}'
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error moving proxy order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


def _generate_order_number(model, prefix, exclude_prefix=None):
    """
    Kolejny numer sekwencyjny dla zleceń zakładanych przez admina, bez zer
    wiodących (PRX/42, PL/7, PRX/PL/13).

    Zlecenia proxy/polskie zakłada ręcznie admin, a kolumna ma UNIQUE w bazie,
    więc sekwencja zostaje (ciągła numeracja jest tu czytelniejsza niż numer
    z ID) — inaczej niż w Order/ShippingRequest, gdzie zamówienia składają
    równolegle klienci (ClickUp 869ekw4p0).

    Radzi sobie z numerami sprzed migracji (PRX/00041 -> PRX/42).
    """
    query = model.query.filter(model.order_number.like(f'{prefix}%'))
    if exclude_prefix:
        query = query.filter(~model.order_number.like(f'{exclude_prefix}%'))
    last_order = query.order_by(model.id.desc()).first()
    if last_order:
        try:
            last_num = int(last_order.order_number.split('/')[-1])
            return f'{prefix}{last_num + 1}'
        except ValueError:
            pass
    return f'{prefix}1'


def generate_proxy_order_number():
    return _generate_order_number(ProxyOrder, 'PRX/', exclude_prefix='PRX/PL/')


def generate_poland_order_number():
    return _generate_order_number(PolandOrder, 'PL/', exclude_prefix='PRX/PL/')


def generate_proxy_to_poland_number():
    return _generate_order_number(PolandOrder, 'PRX/PL/')


@products_bp.route('/api/get-proxy-orders-details', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def get_proxy_orders_details():
    """Get proxy order details for Poland order modal"""
    try:
        data = request.get_json()
        order_ids = data.get('proxy_order_ids', [])

        proxy_orders = ProxyOrder.query.filter(ProxyOrder.id.in_(order_ids)).all()

        orders_data = []
        # Ile sztuk danego produktu zajęły już wcześniejsze pozycje w TYM oknie —
        # bez tego dwie pozycje z tym samym produktem wskazałyby te same sztuki.
        offsety = {}
        # Cache dzielony między WSZYSTKIMI pozycjami tego żądania — bez niego
        # _preview_batch_allocation/_batch_allocation_for_range powtarzałyby dla
        # każdej pozycji z osobna: zapytanie SUM(...) oraz pełny skan zamówień
        # klientów exclusive (w lokalnej bazie 641 aktywnych) z lazy-loadem
        # order.items. Zachowanie identyczne jak bez cache — patrz dokumentacja
        # `cache` w tych funkcjach — tylko policzone raz na żądanie.
        cache = {}
        order_map = None
        for order in proxy_orders:
            items_data = []
            for item in order.items:
                primary_image = item.product.primary_image
                image_url = url_for('static', filename=f'uploads/products/compressed/{primary_image.filename}') if primary_image else url_for('static', filename='img/product-placeholder.svg')

                pid = item.product_id
                offset = offsety.get(pid, 0)
                klienci = []
                for order_id, ilosc in _preview_batch_allocation(pid, item.quantity, offset, cache=cache):
                    if order_map is None:
                        # Zamówienia klientów są już wczytane (z pozycjami) w cache
                        # przez _batch_allocation_for_range — mapa zamiast osobnego
                        # db.session.get() na klienta, żeby nie odpytywać bazy w pętli.
                        order_map = {o.id: o for o in (cache.get('client_orders') or [])}
                    zam = order_map.get(order_id)
                    if not zam:
                        continue
                    ilosc_calego_zamowienia, incl = _order_product_quantities(zam, pid)
                    klienci.append({
                        'order_id': zam.id,
                        'order_number': zam.order_number,
                        'client_name': (zam.user.full_name if zam.user else '—'),
                        'quantity': ilosc,
                        'order_total_quantity': ilosc_calego_zamowienia,
                        # Realna zapisana wartość (nie przycięta do tej partii) — inaczej
                        # wysłanie kolejnej partii po cichu obniżałoby wcześniej zapisane incl
                        # (zapis w _zapisz_incl_na_zamowieniu jest absolutny, nie doda tego z powrotem).
                        'incl_only_quantity': incl,
                        # Samo incl ma sens tylko przy dropach exclusive (album da się
                        # rozdzielić). Preordery to np. pluszaki — okno pokazuje ich
                        # klientów, ale bez pól „samo incl”.
                        # Strona „sprzedaż samych POB-ów”: sama karta — ani albumu, ani incl.
                        'incl_mozliwe': zam.order_type != 'pre_order' and not _ze_samych_pobow(zam),
                        'sam_pob': _ze_samych_pobow(zam),
                    })
                offsety[pid] = offset + (item.quantity or 0)

                items_data.append({
                    'id': item.id,
                    'product': {
                        'id': item.product.id,
                        'name': item.product.name,
                        'image_url': image_url
                    },
                    'quantity': item.quantity,
                    'unit_price': float(item.unit_price) if item.unit_price else 0,
                    'total_price': float(item.total_price) if item.total_price else 0,
                    'clients': klienci,
                })

            orders_data.append({
                'id': order.id,
                'order_number': order.order_number,
                'items': items_data
            })

        return jsonify({
            'success': True,
            'orders': orders_data
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _ze_samych_pobow(order):
    """Zamówienie ze strony exclusive oznaczonej „sprzedaż samych POB-ów”."""
    strona = order.offer_page if order else None
    return bool(strona and strona.pob_only)


def _client_item_qty(item):
    """Efektywna ilość pozycji klienta (uwzględnia częściową/setową realizację)."""
    qty = item.quantity
    if item.fulfilled_quantity is not None and item.fulfilled_quantity < item.quantity:
        qty = item.fulfilled_quantity
    if item.is_set_fulfilled is False:
        qty = 0
    return qty or 0


def _order_product_quantities(order, product_id):
    """Ile sztuk danego produktu ma zamówienie i ile z nich to SAMO INCL.

    Ilość efektywna liczona przez `_client_item_qty` (sety, częściowa realizacja);
    `incl_only_quantity` przycinamy do niej per pozycja, żeby przy częściowo
    zrealizowanym secie nie policzyć incl-a, którego klient nie dostał.

    Zwraca (ilość, ilość_incl).
    """
    ilosc = 0
    incl = 0
    for item in order.items:
        # Gratisy nie są zamawiane w Korei, więc nie zajmują miejsca w kolejce —
        # inaczej gratis jednej osoby zabierałby sztukę zapłaconą przez inną.
        if item.product_id != product_id or item.is_bonus:
            continue
        efektywna = _client_item_qty(item)
        if efektywna <= 0:
            continue
        ilosc += efektywna
        incl += min(item.incl_only_quantity or 0, efektywna)
    return ilosc, incl


def _zapisz_incl_na_zamowieniu(order_id, product_id, incl_qty):
    """Rozkłada `incl_qty` sztuk „samo incl" na pozycje zamówienia z danym produktem.

    Jedno zamówienie może mieć ten sam produkt w kilku pozycjach (np. różne sety),
    a okno partii operuje na sumie — rozdzielamy zachłannie po kolei, przycinając
    do ilości efektywnej każdej pozycji.

    Podnosi ValueError, gdy `incl_qty` przekracza sumę sztuk klienta.
    """
    from modules.orders.models import Order

    order = db.session.get(Order, order_id)
    if not order:
        raise ValueError(f'Nie znaleziono zamówienia {order_id}')

    if incl_qty < 0:
        raise ValueError('Liczba sztuk „samo incl" nie może być ujemna')

    dostepne = 0
    pozycje = []
    for item in order.items:
        if item.product_id != product_id:
            continue
        efektywna = _client_item_qty(item)
        if efektywna <= 0:
            # Pozycja pominięta (np. set jeszcze niedomknięty) — NIE ruszamy jej
            # incl_only_quantity. Zerowanie tutaj wcześniej niszczyło zapisaną
            # wartość: druga pozycja tego samego produktu w tym samym zamówieniu
            # traciła swoje incl, a gdy set później się domykał, klient dostawał
            # stawkę albumową za sztuki, które miały być incl, bez ścieżki poprawy.
            # Wartość i tak nie wpływa na żadną kwotę, dopóki ilość efektywna jest
            # zerowa — `_order_product_quantities` przycina ją przez
            # min(incl, efektywna).
            continue
        dostepne += efektywna
        pozycje.append((item, efektywna))

    if incl_qty > dostepne:
        raise ValueError(
            f'Zamówienie {order.order_number}: „samo incl" = {incl_qty}, '
            f'a klient ma tylko {dostepne} szt. tego produktu'
        )

    zostalo = incl_qty
    for item, efektywna in pozycje:
        przypisane = min(zostalo, efektywna)
        item.incl_only_quantity = przypisane
        zostalo -= przypisane


def _przelicz_sumy_partii(poland_order):
    """Ustawia `total_amount` partii: wartość zakupu pozycji + wysyłka + cło.

    Zwraca samą wartość zakupu pozycji — endpoint Cła/VAT raportuje ją w odpowiedzi.
    Nie commituje; wołający decyduje, kiedy zamknąć transakcję.
    """
    from decimal import Decimal

    wartosc_produktow = Decimal('0')
    for item in poland_order.items:
        product = item.product
        cena = (Decimal(str(product.purchase_price_pln or product.purchase_price or 0))
                if product else Decimal('0'))
        wartosc_produktow += cena * item.quantity

    poland_order.total_amount = (
        wartosc_produktow
        + Decimal(str(poland_order.shipping_cost or 0))
        + Decimal(str(poland_order.customs_cost or 0))
    )
    return wartosc_produktow


def _allocate_product_shipping_fifo(product_id):
    """
    Przydziela koszty wysyłki danego produktu do zamówień klientów wg modelu
    PER PARTIA + FIFO:
      • każda partia (PolandOrderItem) ma stawkę za sztukę — w ogólnym przypadku
        parę stawek (album, incl); jeśli którakolwiek z nich jest NULL (partia
        sprzed rozdzielenia album/incl), obie stawki wynoszą shipping_cost / quantity,
        czyli stary podział po równo,
      • w obrębie sztuk przypadających jednemu zamówieniu klienta sztuki-albumy
        konsumują się przed sztukami-incl (album_qty = ilość − incl_qty, patrz
        `_order_product_quantities`),
      • sztuki zamówione przez klientów są przydzielane do partii w kolejności
        DATY ZŁOŻENIA zamówienia (najstarsze najpierw),
      • partie ustawione w kolejności ich utworzenia (created_at).
    Zwraca {order_id: Decimal koszt_wysyłki_tego_produktu}.
    """
    from modules.orders.models import Order, fifo_order_by
    from modules.products.models import PolandOrder, PolandOrderItem
    from decimal import Decimal

    # Kolejka "slotów" jednostkowych z partii (FIFO wg utworzenia partii)
    poland_items = (
        PolandOrderItem.query
        .join(PolandOrder, PolandOrderItem.poland_order_id == PolandOrder.id)
        .filter(
            PolandOrderItem.product_id == product_id,
            PolandOrder.status != 'anulowane',
        )
        .order_by(PolandOrder.created_at.asc(), PolandOrder.id.asc())
        .all()
    )
    # Sloty jednostkowe: para stawek (album, incl) dla każdej sztuki, w kolejności partii.
    # Partia bez stawek (którakolwiek NULL) = sprzed rozdzielenia — obie stawki równe
    # shipping_cost / quantity, czyli stary podział po równo.
    slots = []
    for pi in poland_items:
        qty = pi.quantity or 0
        if qty <= 0:
            continue
        stawka_album = pi.shipping_cost_album_per_unit
        stawka_incl = pi.shipping_cost_incl_per_unit
        if stawka_album is None or stawka_incl is None:
            po_rowno = Decimal(str(pi.shipping_cost or 0)) / Decimal(qty)
            stawka_album = stawka_incl = po_rowno
        else:
            stawka_album = Decimal(str(stawka_album))
            stawka_incl = Decimal(str(stawka_incl))
        slots.extend([(stawka_album, stawka_incl)] * qty)

    # Zamówienia klientów (exclusive) w kolejności daty złożenia (FIFO). Tylko te,
    # które mają ten produkt — reszta i tak ma 0 sztuk, a przechodzenie po wszystkich
    # zamówieniach sklepu (z doczytywaniem pozycji każdego) trwało dziesiątki sekund.
    from modules.orders.models import OrderItem
    from sqlalchemy.orm import selectinload
    client_orders = (
        Order.query
        .filter(Order.offer_page_id.isnot(None), Order.status != 'anulowane',
                Order.items.any(OrderItem.product_id == product_id))
        .options(selectinload(Order.items))
        .order_by(*fifo_order_by())
        .all()
    )

    alloc = {}
    idx = 0
    for order in client_orders:
        qty, incl_qty = _order_product_quantities(order, product_id)
        if qty <= 0:
            continue
        album_qty = qty - incl_qty
        total = Decimal('0')
        for numer_sztuki in range(qty):
            if idx >= len(slots):
                break  # brak partii dla tych sztuk — koszt naliczy się przy kolejnej
            stawka_album, stawka_incl = slots[idx]
            total += stawka_album if numer_sztuki < album_qty else stawka_incl
            idx += 1
        alloc[order.id] = total.quantize(Decimal('0.01'))
    return alloc


def _batch_allocation_for_range(product_id, batch_start, batch_end, cache=None):
    """Które zamówienia klientów (i ile sztuk) wpadają w zakres [batch_start, batch_end)
    kolejki FIFO sztuk danego produktu.

    Kolejka: zamówienia exclusive wg daty złożenia, każde zajmuje tyle miejsc, ile ma
    sztuk efektywnych. Zwraca listę (order_id, ilość) w kolejności FIFO.

    `cache`: opcjonalny dict do wielokrotnego użycia w obrębie jednego żądania
    (patrz `get_proxy_orders_details`, gdzie ta funkcja woła się osobno dla
    każdej pozycji okna partii). Trzyma raz wczytaną listę zamówień klientów
    (z pozycjami dociągniętymi przez `selectinload`, żeby zabić lazy-load
    `order.items` w pętli niżej) pod kluczem 'client_orders'. Domyślnie None =
    zachowanie jak dotąd, własne zapytanie przy każdym wywołaniu.
    """
    from modules.orders.models import Order, fifo_order_by
    from sqlalchemy.orm import selectinload

    if cache is not None and cache.get('client_orders') is not None:
        client_orders = cache['client_orders']
    else:
        client_orders = (
            Order.query
            .options(selectinload(Order.items))
            .filter(Order.offer_page_id.isnot(None), Order.status != 'anulowane')
            .order_by(*fifo_order_by())
            .all()
        )
        if cache is not None:
            cache['client_orders'] = client_orders

    result = []
    cursor = 0
    for order in client_orders:
        qty, _ = _order_product_quantities(order, product_id)
        if qty <= 0:
            continue
        order_start, order_end = cursor, cursor + qty
        cursor = order_end

        overlap = min(order_end, batch_end) - max(order_start, batch_start)
        if overlap > 0:
            result.append((order.id, overlap))

    return result


def _allocate_batch_units_to_orders(poland_item):
    """
    Dla danej partii produktu (PolandOrderItem) ustala, które zamówienia
    klientów (i ile sztuk) przypadają na TĘ partię — ten sam model PER PARTIA
    + FIFO co _allocate_product_shipping_fifo (partie wg daty utworzenia,
    sztuki klientów wg daty złożenia zamówienia), ale zwraca rozbicie ilości
    zamiast kosztu. Używane do wypełnienia PolandOrderItemOrder.

    Zwraca listę (order_id, ilość), w kolejności FIFO zamówień klientów.
    """
    from modules.products.models import PolandOrder
    from sqlalchemy.orm import aliased

    product_id = poland_item.product_id
    poland_order = poland_item.poland_order

    # Czas utworzenia partii bierzemy Z BAZY, nie z obiektu. Endpoint woła tę
    # funkcję zaraz po flush, gdy `poland_order.created_at` ma jeszcze mikrosekundy
    # z utcnow(), a kolumna `datetime` w MariaDB je obcina. Porównanie z wartością
    # z Pythona uznawało partię za „wcześniejszą od samej siebie" — jej sztuki
    # wpadały do batch_start i okno FIFO przesuwało się poza klientów
    # (brak powiązań od PRX/PL/12).
    ta_partia = aliased(PolandOrder)  # alias: podzapytanie nie skoreluje się z joinem niżej
    created_at_w_bazie = (
        db.session.query(ta_partia.created_at)
        .filter(ta_partia.id == poland_order.id)
        .scalar_subquery()
    )

    earlier_items = (
        PolandOrderItem.query
        .join(PolandOrder, PolandOrderItem.poland_order_id == PolandOrder.id)
        .filter(
            PolandOrderItem.product_id == product_id,
            PolandOrder.status != 'anulowane',
            db.or_(
                PolandOrder.created_at < created_at_w_bazie,
                db.and_(
                    PolandOrder.created_at == created_at_w_bazie,
                    PolandOrder.id < poland_order.id,
                ),
                db.and_(
                    PolandOrder.id == poland_order.id,
                    PolandOrderItem.id < poland_item.id,
                ),
            ),
        )
        .all()
    )
    batch_start = sum(pi.quantity or 0 for pi in earlier_items)
    batch_end = batch_start + (poland_item.quantity or 0)

    return _batch_allocation_for_range(product_id, batch_start, batch_end)


def _preview_batch_allocation(product_id, quantity, offset=0, cache=None):
    """Podgląd przydziału dla partii, której jeszcze NIE ma w bazie (tworzonej w modalu).

    Nowa partia trafia na koniec kolejki FIFO, więc zaczyna się za wszystkimi
    istniejącymi (nieanulowanymi) partiami tego produktu. `offset` przesuwa start,
    gdy w jednym oknie jest kilka pozycji z tym samym produktem — bez niego obie
    wskazywałyby te same sztuki.

    `cache`: patrz `_batch_allocation_for_range` — dodatkowo memoizuje tu sumę
    `juz_w_partiach` per `product_id` pod kluczem 'juz_w_partiach', żeby przy
    kilku pozycjach tego samego produktu w oknie nie odpytywać bazy ponownie.
    Domyślnie None = zachowanie jak dotąd.
    """
    from modules.products.models import PolandOrder

    if cache is not None and product_id in cache.get('juz_w_partiach', {}):
        juz_w_partiach = cache['juz_w_partiach'][product_id]
    else:
        juz_w_partiach = db.session.query(
            db.func.coalesce(db.func.sum(PolandOrderItem.quantity), 0)
        ).join(
            PolandOrder, PolandOrderItem.poland_order_id == PolandOrder.id
        ).filter(
            PolandOrderItem.product_id == product_id,
            PolandOrder.status != 'anulowane',
        ).scalar() or 0
        if cache is not None:
            cache.setdefault('juz_w_partiach', {})[product_id] = juz_w_partiach

    start = int(juz_w_partiach) + offset
    return _batch_allocation_for_range(product_id, start, start + quantity, cache=cache)


def _distribute_proxy_shipping_to_client_orders(product_shipping_costs):
    """
    Przelicza koszty dostawy proxy (Wysyłka KR) na zamówienia klientów (exclusive).

    Model: koszt PER PARTIA, sztuki przydzielane do partii wg daty złożenia
    zamówienia (FIFO) — patrz `_allocate_product_shipping_fifo`. Funkcja jest
    idempotentna: przelicza pełny `proxy_shipping_cost` każdego dotkniętego
    zamówienia od zera (suma po wszystkich jego produktach proxy), więc wielokrotne
    uruchomienie ani podział produktu na wiele partii nie zaniża/nadpisuje kosztów.

    product_shipping_costs: dict {product_id: Decimal} — używamy tylko kluczy
    (lista produktów dotkniętych bieżącą partią).
    """
    from modules.orders.models import Order
    from decimal import Decimal

    if not product_shipping_costs:
        return {}

    affected_product_ids = set(product_shipping_costs.keys())

    # Zamówienia dotknięte = exclusive zamówienia zawierające którykolwiek z produktów partii
    client_orders = Order.query.filter(
        Order.offer_page_id.isnot(None),
        Order.status != 'anulowane'
    ).all()
    affected_orders = [
        o for o in client_orders
        if any(item.product_id in affected_product_ids for item in o.items)
    ]

    # Aby poprawnie odtworzyć PEŁNY koszt zamówienia, przeliczamy wszystkie produkty
    # występujące w dotkniętych zamówieniach (nie tylko te z bieżącej partii).
    pids = set()
    for o in affected_orders:
        for item in o.items:
            if item.product_id is not None:
                pids.add(item.product_id)

    alloc_by_product = {pid: _allocate_product_shipping_fifo(pid) for pid in pids}

    updated_orders = {}
    doplacajacy = []
    for order in affected_orders:
        new_total = Decimal('0')
        counted = set()
        for item in order.items:
            pid = item.product_id
            if pid is None or pid in counted:
                continue
            counted.add(pid)
            new_total += alloc_by_product.get(pid, {}).get(order.id, Decimal('0'))
        old_cost = float(order.proxy_shipping_cost) if order.proxy_shipping_cost else 0
        order.proxy_shipping_cost = new_total
        if new_total > Decimal(str(old_cost)) and order.stage_2_paid > 0:
            doplacajacy.append(order.id)
        updated_orders[order.id] = {'old': old_cost, 'new': float(new_total)}

    # Kolejka partii mogła się zmienić razem z kosztami — odśwież przypięcia
    # (terminy płatności zamówień idą za przypięciami). Kwot nie rusza.
    from modules.products.poland_links import odswiez_przypiecia_produktow
    odswiez_przypiecia_produktow(affected_product_ids)

    from utils.payment_deadlines import ponow_przypomnienia_o_doplacie
    ponow_przypomnienia_o_doplacie('shipping_kr', doplacajacy)

    return updated_orders


def _distribute_customs_vat_to_client_orders(product_customs_percentages):
    """
    Oblicza CŁO/VAT od ceny SPRZEDAŻY i zapisuje na zamówieniach klientów.
    product_customs_percentages: dict {product_id: Decimal percentage}

    Przelicza PEŁNE cło zamówienia: produkty z bieżącej partii wg podanych stawek,
    pozostałe wg stawek zapisanych wcześniej na ich partiach. Dzięki temu cło z kolejnej
    partii DODAJE się do poprzedniego (dawniej je zastępowało, choć bywało już
    opłacone), a ponowny zapis tej samej partii niczego nie dubluje.
    """
    from modules.orders.models import Order, OrderItem
    from decimal import Decimal

    if not product_customs_percentages:
        return {}

    product_ids = list(product_customs_percentages.keys())

    # Stawki z wcześniejszych partii; rosnąco po dacie, więc wygrywa najnowsza.
    stawki = {
        pid: Decimal(str(stawka)) for pid, stawka in
        db.session.query(PolandOrderItem.product_id, PolandOrderItem.customs_vat_percentage)
        .join(PolandOrder, PolandOrderItem.poland_order_id == PolandOrder.id)
        .filter(PolandOrder.status != 'anulowane',
                PolandOrderItem.product_id.isnot(None),
                PolandOrderItem.customs_vat_percentage.isnot(None))
        .order_by(PolandOrder.created_at, PolandOrder.id, PolandOrderItem.id)
    }
    stawki.update(product_customs_percentages)

    # Znajdź exclusive zamówienia klientów (nie anulowane)
    client_orders = Order.query.filter(
        Order.offer_page_id.isnot(None),
        Order.status != 'anulowane'
    ).all()

    updated_customs = {}
    doplacajacy = []
    for order in client_orders:
        customs_total = Decimal('0')
        has_match = False
        for item in order.items:
            percentage = stawki.get(item.product_id)
            if percentage is None:
                continue
            qty = item.quantity
            if item.fulfilled_quantity is not None and item.fulfilled_quantity < item.quantity:
                qty = item.fulfilled_quantity
            if item.is_set_fulfilled is False:
                qty = 0
            # Stawka 0 to zapisana decyzja "bez podatku" — zeruje kwotę zawsze.
            # Stawka dodatnia dotyka zamówienia tylko gdy pozycja jest realizowana
            # I ma cenę, żeby zwykła korekta stawki nie kasowała kwot na pozycjach
            # niezrealizowanych ani przez pozycję gratisową (cena 0), od której
            # i tak nie naliczamy nic (decyzja właścicielki).
            if item.product_id in product_customs_percentages and (
                    percentage == 0 or (item.price and qty > 0)):
                has_match = True
            if percentage > 0 and item.price and qty > 0:
                sale_value = Decimal(str(item.price)) * qty
                customs_total += (sale_value * percentage / Decimal('100')).quantize(Decimal('0.01'))

        if has_match:
            updated_customs[order.id] = {
                'old': float(order.customs_vat_sale_cost) if order.customs_vat_sale_cost else 0,
                'new': float(customs_total)
            }
            order.customs_vat_sale_cost = customs_total
            if (customs_total > Decimal(str(updated_customs[order.id]['old']))
                    and order.stage_3_paid > 0):
                doplacajacy.append(order.id)

    from modules.products.poland_links import odswiez_przypiecia_produktow
    odswiez_przypiecia_produktow(product_ids)

    from utils.payment_deadlines import ponow_przypomnienia_o_doplacie
    ponow_przypomnienia_o_doplacie('customs_vat', doplacajacy)

    return updated_customs


def _notify_distributed_costs(distributed, cost_type):
    """
    Powiadamia klientów (email batchem + push) o kosztach rozdzielonych hurtowo.

    distributed: dict {order_id: {'old': float, 'new': float}} z funkcji
    _distribute_*. Powiadamiamy tylko zamówienia ze zmienionym kosztem > 0 —
    przeliczniki są idempotentne i przy kolejnej partii dotykają też zamówień,
    których koszt się nie zmienił (tych nie spamujemy). Kto opłacił już część
    (wcześniejsza partia), dostaje kwotę DOPŁATY, nie całego kosztu.
    Wywoływać PO commit; błąd powiadomień nie może wywrócić endpointu.
    """
    from modules.orders.models import Order
    from utils.email_manager import EmailManager
    from utils.push_manager import PushManager

    if not distributed:
        return

    changed_ids = [
        oid for oid, costs in distributed.items()
        if costs['new'] > 0 and costs['new'] != costs['old']
    ]
    if not changed_ids:
        return

    orders = Order.query.filter(Order.id.in_(changed_ids)).all()
    orders_costs = []
    for order in orders:
        if cost_type == 'customs_vat':
            zaplacono = order.stage_3_paid
        else:
            zaplacono = order.stage_2_paid
        kwota = round(distributed[order.id]['new'] - float(zaplacono), 2)
        if kwota > 0:
            orders_costs.append((order, kwota))

    try:
        EmailManager.notify_costs_added_bulk(orders_costs, cost_type)
    except Exception as e:
        current_app.logger.error(f"Failed to send bulk cost ({cost_type}) emails: {e}")

    for order, amount in orders_costs:
        try:
            PushManager.notify_cost_added(order, cost_type, amount)
        except Exception as e:
            current_app.logger.error(f"Failed to send cost push for order {order.id}: {e}")


@products_bp.route('/api/create-poland-order', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def create_poland_order():
    """Create a Poland order from proxy orders with shipping costs"""
    from decimal import Decimal
    from modules.orders.models import Order
    try:
        data = request.get_json()
        proxy_order_ids = data.get('proxy_order_ids', [])
        shipping_cost_total = Decimal(str(data.get('shipping_cost_total', 0)))
        tracking_number = data.get('tracking_number', '').strip()
        items_data = data.get('items', [])
        note = data.get('note', '').strip()

        payment_deadline_str = data.get('payment_deadline')
        if not payment_deadline_str:
            return jsonify({'success': False, 'error': 'Termin płatności za wysyłkę jest wymagany.'}), 400

        from datetime import datetime
        try:
            payment_deadline = pl_input_to_utc(datetime.fromisoformat(payment_deadline_str))
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': 'Nieprawidłowy format daty terminu płatności.'}), 400

        if not proxy_order_ids:
            return jsonify({'success': False, 'error': 'Brak zamówień Proxy'}), 400

        poland_number = generate_proxy_to_poland_number()

        main_proxy_order = db.session.get(ProxyOrder, proxy_order_ids[0])
        if not main_proxy_order:
            return jsonify({'success': False, 'error': 'Nie znaleziono zamówienia Proxy'}), 404

        poland_order = PolandOrder(
            order_number=poland_number,
            proxy_order_id=main_proxy_order.id,
            status='zamowione',
            shipping_cost=shipping_cost_total,
            tracking_number=tracking_number if tracking_number else None,
            notes=note if note else None,
            payment_deadline=payment_deadline,
        )
        db.session.add(poland_order)
        db.session.flush()

        total_amount = Decimal('0')
        total_shipping_declared = Decimal('0')
        product_shipping_costs = {}  # {product_id: shipping_cost_total}
        # incl per (order_id, product_id) — zaznaczenie kilku zamówień proxy
        # z tym samym produktem naraz może dać tego samego klienta w dwóch
        # różnych pozycjach items_data; każdy wpis niesie PEŁNĄ wartość
        # incl_only_quantity całego zamówienia, więc bierzemy max (nie sumę,
        # patrz komentarz przy przypisaniu niżej) i zapisujemy RAZ na klucz,
        # po pętli po pozycjach (patrz niżej).
        incl_do_zapisania = {}
        # Rozbicie pozycji do dziennika zdarzeń. Dotąd zapisywany był wyłącznie numer
        # partii, przez co po fakcie nie dało się ustalić, jakie stawki admin wysłał
        # z okna — a przy odwróconych stawkach suma linijki wychodzi identyczna, więc
        # nic innego tego nie zdradza (patrz PRX/PL/14 z 2026-09-01).
        pozycje_do_dziennika = []

        for item_data in items_data:
            proxy_item_id = item_data.get('proxy_order_item_id')
            shipping_cost = Decimal(str(item_data.get('shipping_cost', 0)))

            proxy_item = db.session.get(ProxyOrderItem, proxy_item_id)
            if not proxy_item:
                continue

            raw_album = item_data.get('album_rate')
            raw_incl = item_data.get('incl_rate')
            stawki_podane = raw_album is not None and raw_incl is not None

            album_rate = incl_rate = None
            if stawki_podane:
                album_rate = Decimal(str(raw_album))
                incl_rate = Decimal(str(raw_incl))
                if album_rate < 0 or incl_rate < 0:
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': 'Stawki wysyłki nie mogą być ujemne.'
                    }), 400

            # Zbieramy incl klientów tej pozycji — zapis do bazy dopiero PO pętli
            # po wszystkich pozycjach (patrz incl_do_zapisania wyżej), ale
            # incl_lacznie tej linijki liczymy tu, bo służy do shipping_cost niżej.
            incl_lacznie = 0
            for wpis in item_data.get('clients') or []:
                order_id = wpis.get('order_id')
                if order_id is None:
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': 'Brak identyfikatora zamówienia klienta w danych „samo incl".'
                    }), 400
                try:
                    incl_klienta = int(wpis.get('incl_only_quantity') or 0)
                except (TypeError, ValueError):
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': 'Nieprawidłowa liczba sztuk „samo incl".'
                    }), 400

                if incl_klienta < 0:
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': 'Liczba sztuk „samo incl" nie może być ujemna.'
                    }), 400

                if incl_klienta > 0:
                    zam_klienta = db.session.get(Order, order_id)
                    if zam_klienta and zam_klienta.order_type == 'pre_order':
                        db.session.rollback()
                        return jsonify({
                            'success': False,
                            'error': (f'Zamówienie {zam_klienta.order_number} to preorder — '
                                      '„samo incl" dotyczy tylko dropów exclusive.')
                        }), 400
                    if zam_klienta and _ze_samych_pobow(zam_klienta):
                        db.session.rollback()
                        return jsonify({
                            'success': False,
                            'error': (f'Zamówienie {zam_klienta.order_number} jest ze sprzedaży '
                                      'samych POB-ów — tam nie ma albumu ani „samo incl".')
                        }), 400

                # incl_w_partii: ile z incl_klienta (pełnej wartości CAŁEGO zamówienia)
                # mieści się w TEJ partii — może być mniejsze niż incl_klienta, gdy
                # sztuki klienta rozjeżdżają się między partie. Do zapisania na
                # zamówieniu (incl_do_zapisania) zawsze idzie incl_klienta bez zmian;
                # incl_w_partii służy WYŁĄCZNIE do album_lacznie/incl_lacznie tej
                # linijki. Starsi klienci API tego pola nie wysyłają — wtedy zakładamy
                # całość (zachowanie jak przed rozdzieleniem).
                raw_incl_w_partii = wpis.get('incl_w_partii')
                if raw_incl_w_partii is None:
                    incl_w_partii = incl_klienta
                else:
                    try:
                        incl_w_partii = int(raw_incl_w_partii)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return jsonify({
                            'success': False,
                            'error': 'Nieprawidłowa liczba sztuk „samo incl" w tej partii.'
                        }), 400
                    if (incl_w_partii < 0 or incl_w_partii > incl_klienta
                            or incl_w_partii > proxy_item.quantity):
                        db.session.rollback()
                        return jsonify({
                            'success': False,
                            'error': ('Nieprawidłowa liczba sztuk „samo incl" w tej partii '
                                      f'dla zamówienia {order_id}.')
                        }), 400

                klucz = (order_id, proxy_item.product_id)
                # NIE sumować: incl_klienta to zawsze PEŁNA wartość incl_only_quantity
                # całego zamówienia (patrz komentarz wyżej), więc gdy ten sam klient
                # występuje w kilku pozycjach tego okna (kilka zamówień proxy z tym
                # samym produktem zaznaczone naraz), każdy wpis niesie tę samą liczbę.
                # Suma podwoiłaby ją; max jest bezpieczny nawet gdyby wpisy się
                # rozjechały (np. front nie zdążył zsynchronizować pól).
                incl_do_zapisania[klucz] = max(incl_do_zapisania.get(klucz, 0), incl_klienta)
                incl_lacznie += incl_w_partii

            if stawki_podane:
                album_lacznie = (proxy_item.quantity or 0) - incl_lacznie
                if album_lacznie < 0:
                    db.session.rollback()
                    return jsonify({
                        'success': False,
                        'error': ('Suma sztuk „samo incl" przekracza ilość w partii '
                                  f'produktu {proxy_item.product_id}.')
                    }), 400
                # Suma linijki liczona po stronie serwera — front pokazuje ją tylko poglądowo.
                shipping_cost = (album_rate * album_lacznie
                                 + incl_rate * incl_lacznie).quantize(Decimal('0.01'))

            proxy_item.shipping_cost_total = shipping_cost
            proxy_item.shipping_cost_per_item = shipping_cost / proxy_item.quantity if proxy_item.quantity > 0 else 0

            # Zbierz koszty wysyłki per produkt do dystrybucji. Gdy stawki zostały
            # podane (album_rate/incl_rate), produkt musi trafić do przeliczenia
            # nawet przy sumie 0 (darmowa wysyłka) — inaczej zapisane incl nie
            # wyzwoli przeliczenia wcześniejszych partii tego produktu. Stara
            # ścieżka (bez stawek) zostaje bez zmian: tylko shipping_cost > 0.
            if shipping_cost > 0 or stawki_podane:
                pid = proxy_item.product_id
                product_shipping_costs[pid] = product_shipping_costs.get(pid, Decimal('0')) + shipping_cost

            poland_item = PolandOrderItem(
                poland_order_id=poland_order.id,
                proxy_order_item_id=proxy_item.id,
                product_id=proxy_item.product_id,
                # order_id: legacy, nigdy nie jest wypełniane (jedna partia bywa
                # sumą wielu zamówień klientów) — prawdziwe powiązanie niżej,
                # przez PolandOrderItemOrder / _allocate_batch_units_to_orders.
                order_id=proxy_item.order_id,
                quantity=proxy_item.quantity,
                shipping_cost=shipping_cost,
                shipping_cost_album_per_unit=album_rate,
                shipping_cost_incl_per_unit=incl_rate,
                selected_size=proxy_item.selected_size,
            )
            db.session.add(poland_item)
            db.session.flush()

            for allocated_order_id, allocated_qty in _allocate_batch_units_to_orders(poland_item):
                db.session.add(PolandOrderItemOrder(
                    poland_order_item_id=poland_item.id,
                    order_id=allocated_order_id,
                    quantity=allocated_qty,
                ))

            pozycje_do_dziennika.append({
                'product_id': proxy_item.product_id,
                'quantity': proxy_item.quantity,
                'shipping_cost': float(shipping_cost),
                'album_rate': float(album_rate) if album_rate is not None else None,
                'incl_rate': float(incl_rate) if incl_rate is not None else None,
                'incl_w_partii': incl_lacznie,
            })

            total_amount += proxy_item.total_price + shipping_cost
            total_shipping_declared += shipping_cost

        # Zapis wyboru album/incl na zamówieniach klientów — RAZ na (order_id,
        # product_id), zsumowane przez wszystkie pozycje okna. MUSI się wykonać
        # przed dystrybucją kosztów niżej — _distribute_proxy_shipping_to_client_orders
        # czyta incl_only_quantity prosto z pozycji zamówienia.
        for (order_id, product_id), suma_incl in incl_do_zapisania.items():
            try:
                _zapisz_incl_na_zamowieniu(order_id, product_id, suma_incl)
            except ValueError as blad:
                db.session.rollback()
                return jsonify({'success': False, 'error': str(blad)}), 400

        poland_order.total_amount = total_amount

        for proxy_id in proxy_order_ids:
            proxy_order = db.session.get(ProxyOrder, proxy_id)
            if proxy_order:
                proxy_order.shipping_cost_total = shipping_cost_total
                proxy_order.shipping_cost_declared = total_shipping_declared
                proxy_order.shipping_cost_difference = shipping_cost_total - total_shipping_declared
                # NIE zmieniamy order_type — typ musi zostać oryginalny
                # dla poprawnego rozliczania already_ordered w "Do zamówienia"

        # Auto-fill proxy shipping costs na zamówieniach klientów
        distributed_shipping = _distribute_proxy_shipping_to_client_orders(product_shipping_costs) or {}

        # Automatyczna zmiana statusu zamówień klientów na 'w_drodze_polska'
        _update_client_orders_on_polska_ordered()

        db.session.commit()

        log_activity(
            user=current_user,
            action='poland_order_created',
            entity_type='poland_order',
            entity_id=poland_order.id,
            new_value={'order_number': poland_number, 'pozycje': pozycje_do_dziennika}
        )

        # Log per-order proxy shipping distribution
        for oid, costs in distributed_shipping.items():
            log_activity(
                user=current_user,
                action='proxy_shipping_distributed',
                entity_type='order',
                entity_id=oid,
                old_value={'proxy_shipping_cost': costs['old']},
                new_value={'proxy_shipping_cost': costs['new'], 'amount': costs['new']}
            )

        # Powiadom klientów o naliczonym koszcie wysyłki KR (email batch + push)
        _notify_distributed_costs(distributed_shipping, 'proxy_shipping')

        return jsonify({
            'success': True,
            'order_number': poland_number,
            'order_id': poland_order.id
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error creating Poland order: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ==========================================
# Poland Orders - Cło/VAT
# ==========================================
def _wartosc_jednostkowa_do_cla(product):
    """
    Wartosc jednej sztuki, od ktorej liczy sie Clo/VAT.

    Bierzemy cene sprzedazy, czyli to, co placa klienci. Ten ekran sluzy do
    rozdzielenia kosztu cla na zamowienia klientow, a NIE do deklaracji celnej.

    Wczesniej brano `purchase_price_pln`, ktore potrafi rozjechac sie z cena
    w walucie: pole jest w formularzu produktu tylko do odczytu, ale masowa
    edycja pozwala wpisac je recznie, a duplikowanie produktu kopiuje je 1:1.
    OT8 „Hello Live" mial tam 49 zl (cena jednej karty) zamiast 392 zl za caly
    zestaw osmiu, wiec clo liczylo sie od zlej kwoty.
    """
    from decimal import Decimal
    if product is None or product.sale_price is None:
        return Decimal('0')
    return Decimal(str(product.sale_price))


@products_bp.route('/api/poland-order-customs/<int:order_id>', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def get_poland_order_customs(order_id):
    """Pobierz dane CŁO/VAT dla zamówienia Poland"""
    try:
        poland_order = PolandOrder.query.get_or_404(order_id)
        items_data = []
        for item in poland_order.items:
            product = item.product
            wartosc_jednostkowa = _wartosc_jednostkowa_do_cla(product)
            primary_image = product.primary_image if product else None
            image_url = None
            if primary_image:
                image_url = f'/static/uploads/products/compressed/{primary_image.filename}'

            items_data.append({
                'id': item.id,
                'product_name': product.name if product else '-',
                'product_image': image_url,
                'unit_value': float(wartosc_jednostkowa),
                'quantity': item.quantity,
                'product_value': float(wartosc_jednostkowa * item.quantity),
                'customs_vat_percentage': float(item.customs_vat_percentage or 0),
                'customs_vat_amount': float(item.customs_vat_amount or 0),
            })

        return jsonify({
            'success': True,
            'order_id': poland_order.id,
            'order_number': poland_order.order_number,
            'customs_cost': float(poland_order.customs_cost or 0),
            'items': items_data
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/api/poland-orders-customs-bulk', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def get_poland_orders_customs_bulk():
    """Pobierz dane CŁO/VAT dla wielu zamówień Poland (bulk)"""
    try:
        data = request.get_json()
        order_ids = data.get('order_ids', [])
        if not order_ids:
            return jsonify({'success': False, 'error': 'Brak zamówień'}), 400

        orders_data = []
        for order_id in order_ids:
            poland_order = db.session.get(PolandOrder, order_id)
            if not poland_order:
                continue

            items_data = []
            for item in poland_order.items:
                product = item.product
                wartosc_jednostkowa = _wartosc_jednostkowa_do_cla(product)
                primary_image = product.primary_image if product else None
                image_url = None
                if primary_image:
                    image_url = f'/static/uploads/products/compressed/{primary_image.filename}'

                items_data.append({
                    'id': item.id,
                    'product_name': product.name if product else '-',
                    'product_image': image_url,
                    'unit_value': float(wartosc_jednostkowa),
                    'quantity': item.quantity,
                    'product_value': float(wartosc_jednostkowa * item.quantity),
                    'customs_vat_percentage': float(item.customs_vat_percentage or 0),
                    'customs_vat_amount': float(item.customs_vat_amount or 0),
                })

            orders_data.append({
                'order_id': poland_order.id,
                'order_number': poland_order.order_number,
                'customs_cost': float(poland_order.customs_cost or 0),
                'items': items_data
            })

        return jsonify({'success': True, 'orders': orders_data})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _zamowienia_partii(partia):
    """Id zamówień klientek przypiętych do pozycji partii."""
    ids = {link.order_id
           for item in partia.items
           for link in PolandOrderItemOrder.query.filter_by(poland_order_item_id=item.id)}
    return sorted(ids)


def _powiadom_o_terminach_partii(zmiany):
    """Woła wspólną reakcję na zmianę terminów PO commicie; błąd nie psuje zapisu.

    zmiany: [(partia_id, etap, nowy_termin)] — wszystko z JEDNEJ zmiany admina idzie
    jednym wywołaniem, żeby klientka dostała jeden mail (także E2 + E3 naraz albo
    zbiorcze cło kilku partii).
    """
    if not zmiany:
        return 0
    try:
        from utils.payment_deadlines import po_zmianie_terminow
        krotki = [(etap, _zamowienia_partii(db.session.get(PolandOrder, partia_id)), termin)
                  for partia_id, etap, termin in zmiany]
        return po_zmianie_terminow(krotki)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Nie udało się powiadomić o zmianie terminów partii %s',
                                     sorted({partia_id for partia_id, _, _ in zmiany}))
        return 0


@products_bp.route('/api/poland-orders/<int:id>/deadlines', methods=['PUT'])
@login_required
@role_required('admin', 'mod')
def update_poland_order_deadlines(id):
    """Zmiana terminów płatności E2 (wysyłka z Korei) i E3 (cło/VAT) partii PL."""
    from datetime import datetime, timezone
    from utils.timeutil import parse_pl_input

    partia = PolandOrder.query.get_or_404(id)
    if partia.status == 'anulowane':
        return jsonify({'success': False,
                        'error': 'Partia jest anulowana — nie można zmienić terminów.'}), 409
    data = request.get_json(silent=True) or {}
    teraz = datetime.now(timezone.utc)
    zmiany = {}  # etap -> nowy termin (tylko faktycznie zmienione, niepuste)

    def _wczytaj(klucz, wymagany, komunikat):
        """Zwraca (ustawic, wartosc, blad)."""
        if klucz not in data:
            return False, None, None
        surowa = data.get(klucz)
        try:
            wartosc = parse_pl_input((surowa or '').strip() or None)
        except (ValueError, TypeError, AttributeError):
            return False, None, 'Nieprawidłowy format daty terminu płatności.'
        if wartosc is None:
            if wymagany:
                return False, None, komunikat
            return True, None, None
        return True, wartosc, None

    ust2, e2, blad = _wczytaj('payment_deadline', True, 'Termin płatności za wysyłkę jest wymagany.')
    if blad:
        return jsonify({'success': False, 'error': blad}), 400
    ust3, e3, blad = _wczytaj('customs_payment_deadline', False, '')
    if blad:
        return jsonify({'success': False, 'error': blad}), 400

    if ust2 and e2 != partia.payment_deadline:
        if e2 <= teraz:
            return jsonify({'success': False, 'error': 'Termin płatności za wysyłkę musi być w przyszłości.'}), 400
        zmiany['shipping_kr'] = e2
    if ust3 and e3 is not None and e3 != partia.customs_payment_deadline:
        if e3 <= teraz:
            return jsonify({'success': False, 'error': 'Termin płatności za cło/VAT musi być w przyszłości.'}), 400
        zmiany['customs_vat'] = e3

    if 'shipping_kr' in zmiany:
        partia.payment_deadline = zmiany['shipping_kr']
    if 'customs_vat' in zmiany:
        partia.customs_payment_deadline = zmiany['customs_vat']
    elif ust3 and e3 is None:
        partia.customs_payment_deadline = None
    db.session.commit()

    maile = _powiadom_o_terminach_partii(
        [(partia.id, etap, termin) for etap, termin in zmiany.items()]) or 0

    if zmiany:
        log_activity(user=current_user, action='poland_order_deadlines_updated',
                     entity_type='poland_order', entity_id=partia.id,
                     new_value={etap: t.isoformat() for etap, t in zmiany.items()})
    return jsonify({'success': True, 'mails': maile})


@products_bp.route('/api/update-poland-customs-vat', methods=['PUT'])
@login_required
@role_required('admin', 'mod')
def update_poland_customs_vat():
    """Zapisz CŁO/VAT dla produktów w zamówieniach Poland"""
    from decimal import Decimal
    try:
        data = request.get_json()
        items_data = data.get('items', [])
        no_customs = bool(data.get('no_customs'))

        if not items_data:
            return jsonify({'success': False, 'error': 'Brak danych do zapisania'}), 400

        # Termin płatności wymagany tylko wtedy, gdy cło faktycznie będzie do zapłaty.
        # Przy 'bez cła/VAT' nie ma płatności, więc nie ma też terminu.
        from datetime import datetime
        customs_deadline = None
        if not no_customs:
            customs_deadline_str = data.get('customs_payment_deadline')
            if not customs_deadline_str:
                return jsonify({'success': False, 'error': 'Termin płatności za Cło/VAT jest wymagany.'}), 400
            try:
                customs_deadline = pl_input_to_utc(datetime.fromisoformat(customs_deadline_str))
            except (ValueError, TypeError):
                return jsonify({'success': False, 'error': 'Nieprawidłowy format daty terminu płatności.'}), 400

        affected_order_ids = set()
        updated_items = []
        product_customs_percentages = {}  # {product_id: percentage}

        for item_data in items_data:
            item_id = item_data.get('poland_order_item_id')

            if no_customs:
                # "Bez cła/VAT" dotyczy CAŁEJ paczki — każda pozycja dostaje 0,
                # niezależnie od tego, co było w polu %.
                percentage = Decimal('0')
            else:
                # Kontrakt z frontem (static/js/pages/admin/stock-orders.js):
                # puste pole % jest wysyłane jako null i oznacza BRAK DECYZJI.
                # Takiej pozycji nie dotykamy — zachowuje dotychczasową wartość
                # (NULL = nieustalone albo wcześniejszą stawkę). Zapisujemy tylko
                # faktycznie wpisane liczby, w tym jawne 0 ("ustalono: bez podatku").
                # Inaczej pusty wiersz w modalu zbiorczym zapisałby 0 i skasował
                # etap E3 na zamówieniach klientów z tym produktem.
                raw_percentage = item_data.get('customs_vat_percentage')
                if raw_percentage is None or (isinstance(raw_percentage, str)
                                              and not raw_percentage.strip()):
                    continue
                percentage = Decimal(str(raw_percentage))

            item = db.session.get(PolandOrderItem, item_id)
            if not item:
                continue

            product = item.product
            wartosc_jednostkowa = _wartosc_jednostkowa_do_cla(product)
            product_value = wartosc_jednostkowa * item.quantity
            customs_amount = (product_value * percentage / Decimal('100')).quantize(Decimal('0.01'))

            item.customs_vat_percentage = percentage
            item.customs_vat_amount = customs_amount
            affected_order_ids.add(item.poland_order_id)

            # Zbierz procent cła per produkt do dystrybucji na zamówienia klientów.
            # Stawka 0 też musi tu trafić — to zapisana decyzja "bez podatku",
            # która ma wyzerować kwotę na zamówieniach klientów.
            if item.product_id:
                product_customs_percentages[item.product_id] = percentage

            updated_items.append({
                'id': item.id,
                'customs_vat_percentage': float(percentage),
                'customs_vat_amount': float(customs_amount),
            })

        # Przelicz sumy zamówień Poland
        updated_orders = []
        zmienione_terminy_e3 = []  # [(partia_id, nowy_termin)] — mail po commicie
        for order_id in affected_order_ids:
            poland_order = db.session.get(PolandOrder, order_id)
            if not poland_order:
                continue

            total_customs = Decimal('0')
            for item in poland_order.items:
                total_customs += item.customs_vat_amount or Decimal('0')

            poland_order.customs_cost = total_customs
            total_product_value = _przelicz_sumy_partii(poland_order)

            # Termin płatności za Cło/VAT: ustawiany przy naliczeniu, czyszczony przy 'bez cła'
            stary_termin_e3 = poland_order.customs_payment_deadline
            poland_order.customs_payment_deadline = None if no_customs else customs_deadline
            if (customs_deadline is not None and not no_customs
                    and stary_termin_e3 is not None and stary_termin_e3 != customs_deadline):
                zmienione_terminy_e3.append((poland_order.id, customs_deadline))

            updated_orders.append({
                'order_id': poland_order.id,
                'customs_cost': float(total_customs),
                'total_amount': float(poland_order.total_amount),
                'product_value': float(total_product_value),
            })

        # Auto-fill CŁO/VAT od ceny SPRZEDAŻY na zamówieniach klientów
        distributed_customs = _distribute_customs_vat_to_client_orders(product_customs_percentages) or {}

        # Blokada: nie wolno wyzerować cła, które klient już opłacił albo zgłosił
        # do weryfikacji — powstałaby nadpłata do ręcznego zwrotu.
        from modules.orders.models import Order as ClientOrder
        blocked = []
        for oid, costs in distributed_customs.items():
            if costs['old'] > 0 and costs['new'] == 0:
                client_order = db.session.get(ClientOrder, oid)
                if client_order and client_order.has_customs_vat_payment:
                    blocked.append(client_order.order_number)
        if blocked:
            db.session.rollback()
            return jsonify({
                'success': False,
                'error': ('Nie można wyzerować Cła/VAT — zamówienia '
                          + ', '.join(sorted(blocked))
                          + ' mają już opłacony ten etap.')
            }), 409

        db.session.commit()

        _powiadom_o_terminach_partii(
            [(partia_id, 'customs_vat', termin) for partia_id, termin in zmienione_terminy_e3])

        log_activity(
            user=current_user,
            action='poland_customs_vat_updated',
            entity_type='poland_order',
            new_value={'updated_orders': len(updated_orders), 'updated_items': len(updated_items)}
        )

        # Log per-order customs/VAT distribution
        for oid, costs in distributed_customs.items():
            log_activity(
                user=current_user,
                action='customs_vat_distributed',
                entity_type='order',
                entity_id=oid,
                old_value={'customs_vat_sale_cost': costs['old']},
                new_value={'customs_vat_sale_cost': costs['new'], 'amount': costs['new']}
            )

        # Powiadom klientów o naliczonym Cle/VAT (email batch + push)
        _notify_distributed_costs(distributed_customs, 'customs_vat')

        return jsonify({
            'success': True,
            'updated_items': updated_items,
            'updated_orders': updated_orders,
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating customs/VAT: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ==========================================
# Search Variant Groups (AJAX)
# ==========================================
@products_bp.route('/search-variant-groups', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def search_variant_groups():
    """Search variant groups by name (for adding product to existing group)"""

    query_term = request.args.get('q', '').strip()
    exclude_ids_str = request.args.get('exclude_ids', '').strip()

    if not query_term or len(query_term) < 2:
        return jsonify({'groups': []})

    # Parse exclude IDs
    exclude_ids = []
    if exclude_ids_str:
        try:
            exclude_ids = [int(id_str) for id_str in exclude_ids_str.split(',') if id_str]
        except ValueError:
            pass

    # Search query
    query = VariantGroup.query.filter(
        VariantGroup.name.like(f'%{query_term}%')
    )

    # Exclude groups
    if exclude_ids:
        query = query.filter(~VariantGroup.id.in_(exclude_ids))

    # Limit results
    groups = query.limit(20).all()

    # Format results
    results = []
    for group in groups:
        results.append({
            'id': group.id,
            'name': group.name,
            'product_count': len(group.products)
        })

    return jsonify({'groups': results})


# ==========================================
# Get Variant Group Details (AJAX)
# ==========================================
@products_bp.route('/variant-group/<int:group_id>', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def get_variant_group(group_id):
    """Get full variant group data with products"""

    group = VariantGroup.query.get_or_404(group_id)

    # Get all products in this group
    products = []
    for product in group.products:
        primary_image = product.primary_image
        image_url = f"/static/{primary_image.path_compressed}" if primary_image else "/static/img/product-placeholder.svg"

        products.append({
            'id': product.id,
            'name': product.name,
            'sku': product.sku or '',
            'image_url': image_url,
            'series': product.series.name if product.series else 'Brak serii',
            'type': product.product_type.name if product.product_type else 'Brak typu',
            'price': float(product.sale_price) if product.sale_price else 0.0
        })

    return jsonify({
        'success': True,
        'group': {
            'id': group.id,
            'name': group.name,
            'products': products
        }
    })


# ==========================================
# Get Product Data (AJAX)
# ==========================================
@products_bp.route('/<int:product_id>/data', methods=['GET'])
@login_required
@role_required('admin', 'mod')
def get_product_data(product_id):
    """Get product data for adding to variant group"""

    product = Product.query.get_or_404(product_id)

    primary_image = product.primary_image
    image_url = f"/static/{primary_image.path_compressed}" if primary_image else "/static/img/product-placeholder.svg"

    return jsonify({
        'success': True,
        'product': {
            'id': product.id,
            'name': product.name,
            'sku': product.sku or '',
            'image_url': image_url,
            'series': product.series.name if product.series else 'Brak serii',
            'type': product.product_type.name if product.product_type else 'Brak typu',
            'price': float(product.sale_price) if product.sale_price else 0.0
        }
    })


# ==========================================
# MASS EDIT
# ==========================================

@products_bp.route('/mass-edit')
@login_required
@role_required('admin', 'mod')
def mass_edit():
    """Mass edit page — opened from bulk toolbar"""
    ids_param = request.args.get('ids', '')
    if not ids_param:
        flash('Nie wybrano produktów do edycji.', 'error')
        return redirect(url_for('products.list_products'))

    product_ids = [int(x) for x in ids_param.split(',') if x.strip().isdigit()]
    if not product_ids:
        flash('Nieprawidłowe ID produktów.', 'error')
        return redirect(url_for('products.list_products'))

    from modules.auth.models import Settings
    max_images = Settings.get_value('warehouse_image_max_per_product', 10)

    return render_template('admin/warehouse/mass_edit.html', product_ids=product_ids, max_images=max_images)


@products_bp.route('/mass-edit/data')
@login_required
@role_required('admin', 'mod')
def mass_edit_data():
    """JSON endpoint — returns product data + select options"""
    from modules.auth.models import Settings

    ids_param = request.args.get('ids', '')
    product_ids = [int(x) for x in ids_param.split(',') if x.strip().isdigit()]

    products = Product.query.filter(Product.id.in_(product_ids)).all()

    max_images = Settings.get_value('warehouse_image_max_per_product', 10)

    products_data = []
    for p in products:
        images = {}
        for img in p.images.order_by(ProductImage.sort_order).all():
            images[str(img.sort_order)] = {
                'id': img.id,
                'filename': img.filename,
                'path_compressed': img.path_compressed,
                'is_primary': img.is_primary
            }

        products_data.append({
            'id': p.id,
            'name': p.name,
            'sku': p.sku or '',
            'ean': p.ean or '',
            'description': p.description or '',
            'category_id': p.category_id,
            'manufacturer_id': p.manufacturer_id,
            'series_id': p.series_id,
            'product_type_id': p.product_type_id,
            'supplier_id': p.supplier_id,
            'sale_price': float(p.sale_price) if p.sale_price else None,
            'purchase_price': float(p.purchase_price) if p.purchase_price else None,
            'purchase_currency': p.purchase_currency or 'PLN',
            'purchase_price_pln': float(p.purchase_price_pln) if p.purchase_price_pln else None,
            'margin': float(p.margin) if p.margin else None,
            'quantity': p.quantity or 0,
            'length': float(p.length) if p.length else None,
            'width': float(p.width) if p.width else None,
            'height': float(p.height) if p.height else None,
            'weight': float(p.weight) if p.weight else None,
            'is_active': p.is_active,
            'tags': ', '.join([t.name for t in p.tags]) if p.tags else '',
            'sizes': ', '.join([s.name for s in p.sizes]) if p.sizes else '',
            'images': images
        })

    from modules.products.models import Manufacturer, ProductSeries
    from modules.products.models import Category, Supplier, Tag
    try:
        from modules.products.models import ProductType
        product_types = [{'id': pt.id, 'name': pt.name} for pt in ProductType.query.order_by(ProductType.name).all()]
    except Exception:
        product_types = []

    options = {
        'categories': [{'id': c.id, 'name': c.name} for c in Category.query.order_by(Category.name).all()],
        'manufacturers': [{'id': m.id, 'name': m.name} for m in Manufacturer.query.order_by(Manufacturer.name).all()],
        'series': [{'id': s.id, 'name': s.name} for s in ProductSeries.query.order_by(ProductSeries.name).all()],
        'product_types': product_types,
        'suppliers': [{'id': s.id, 'name': s.name} for s in Supplier.query.order_by(Supplier.name).all()],
        'tags': [{'id': t.id, 'name': t.name} for t in Tag.query.order_by(Tag.name).all()],
        'currencies': ['PLN', 'KRW', 'USD']
    }

    return jsonify({
        'success': True,
        'products': products_data,
        'options': options,
        'settings': {
            'max_images': max_images
        }
    })


@products_bp.route('/mass-edit/save', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def mass_edit_save():
    """Save mass-edited products"""
    import re
    from modules.products.models import Manufacturer, ProductSeries
    from modules.products.models import Category, Supplier, Tag

    try:
        from modules.products.models import ProductType
    except ImportError:
        ProductType = None

    data = request.get_json()
    products_data = data.get('products', [])

    if not products_data:
        return jsonify({'success': False, 'error': 'Brak danych do zapisania'}), 400

    results = {'success': 0, 'failed': 0, 'errors': []}

    for item in products_data:
        product_id = item.get('id')
        try:
            with db.session.begin_nested():
                product = db.session.get(Product, product_id)
                if not product:
                    raise ValueError(f'Produkt ID {product_id} nie istnieje')

                # Simple fields
                for field in ['name', 'sku', 'ean', 'description', 'purchase_currency',
                              'sale_price', 'purchase_price', 'purchase_price_pln',
                              'margin', 'quantity', 'length', 'width', 'height', 'weight']:
                    if field in item:
                        val = item[field]
                        if val == '' or val is None:
                            if field == 'name':
                                raise ValueError('Nazwa produktu jest wymagana')
                            if field == 'sale_price':
                                raise ValueError('Cena sprzedaży jest wymagana')
                            val = None
                        setattr(product, field, val)

                # Boolean
                if 'is_active' in item:
                    product.is_active = bool(item['is_active'])

                # FK fields with auto-create
                fk_mappings = {
                    'category_id': (Category, 'name', {}),
                    'manufacturer_id': (Manufacturer, 'name', {}),
                    'series_id': (ProductSeries, 'name', {}),
                    'supplier_id': (Supplier, 'name', {}),
                }

                if ProductType:
                    fk_mappings['product_type_id'] = (ProductType, 'name', {'slug_field': True})

                for field, (model, name_attr, opts) in fk_mappings.items():
                    if field in item:
                        val = item[field]
                        if val is None or val == '' or val == 0:
                            setattr(product, field, None)
                        elif isinstance(val, int):
                            setattr(product, field, val)
                        elif isinstance(val, str):
                            existing = model.query.filter(
                                getattr(model, name_attr).ilike(val.strip())
                            ).first()
                            if existing:
                                setattr(product, field, existing.id)
                            else:
                                kwargs = {name_attr: val.strip()}
                                if opts.get('slug_field') and hasattr(model, 'slug'):
                                    kwargs['slug'] = re.sub(r'[^a-z0-9]+', '-', val.strip().lower()).strip('-')
                                new_entity = model(**kwargs)
                                db.session.add(new_entity)
                                db.session.flush()
                                setattr(product, field, new_entity.id)

                # Tags (comma-separated string)
                if 'tags' in item:
                    tag_str = item['tags']
                    if tag_str is None or tag_str == '':
                        product.tags = []
                    else:
                        tag_names = [t.strip() for t in str(tag_str).split(',') if t.strip()]
                        tag_objects = []
                        for tn in tag_names:
                            tag = Tag.query.filter(Tag.name.ilike(tn)).first()
                            if not tag:
                                tag = Tag(name=tn)
                                db.session.add(tag)
                                db.session.flush()
                            tag_objects.append(tag)
                        product.tags = tag_objects

                # Sizes (comma-separated string)
                if 'sizes' in item:
                    size_str = item['sizes']
                    if size_str is None or size_str == '':
                        product.sizes = []
                    else:
                        size_names = [s.strip() for s in str(size_str).split(',') if s.strip()]
                        size_objects = []
                        for sn in size_names:
                            size = Size.query.filter(Size.name.ilike(sn)).first()
                            if not size:
                                size = Size(name=sn)
                                db.session.add(size)
                                db.session.flush()
                            size_objects.append(size)
                        product.sizes = size_objects

            results['success'] += 1

        except Exception as e:
            results['failed'] += 1
            results['errors'].append({
                'product_id': product_id,
                'name': item.get('name', f'ID {product_id}'),
                'error': str(e)
            })

    db.session.commit()

    return jsonify({
        'success': True,
        'results': results
    })


@products_bp.route('/mass-edit/upload-image', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def mass_edit_upload_image():
    """Upload single image for a product slot"""
    from utils.image_processor import process_upload, allowed_file, delete_image_files

    product_id = request.form.get('product_id', type=int)
    slot = request.form.get('slot', type=int)

    if not product_id or not slot:
        return jsonify({'success': False, 'error': 'Brak product_id lub slot'}), 400

    product = db.session.get(Product, product_id)
    if not product:
        return jsonify({'success': False, 'error': 'Produkt nie istnieje'}), 404

    if 'image' not in request.files:
        return jsonify({'success': False, 'error': 'Brak pliku'}), 400

    file = request.files['image']
    if not file.filename or not allowed_file(file.filename):
        return jsonify({'success': False, 'error': 'Nieprawidłowy format pliku'}), 400

    try:
        upload_folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'products')

        existing = ProductImage.query.filter_by(product_id=product_id, sort_order=slot).first()
        if existing:
            delete_image_files(existing.path_original, existing.path_compressed)
            db.session.delete(existing)

        image_data = process_upload(file, upload_folder)
        product_image = ProductImage(
            product_id=product_id,
            filename=image_data['filename'],
            path_original=image_data['path_original'],
            path_compressed=image_data['path_compressed'],
            is_primary=(slot == 1),
            sort_order=slot
        )
        db.session.add(product_image)
        db.session.commit()

        return jsonify({
            'success': True,
            'path_compressed': image_data['path_compressed'],
            'filename': image_data['filename']
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@products_bp.route('/mass-edit/delete-image', methods=['POST'])
@login_required
@role_required('admin', 'mod')
def mass_edit_delete_image():
    """Delete image from a product slot"""
    from utils.image_processor import delete_image_files

    data = request.get_json()
    product_id = data.get('product_id')
    slot = data.get('slot')

    if not product_id or not slot:
        return jsonify({'success': False, 'error': 'Brak product_id lub slot'}), 400

    try:
        existing = ProductImage.query.filter_by(product_id=product_id, sort_order=slot).first()
        if existing:
            delete_image_files(existing.path_original, existing.path_compressed)
            db.session.delete(existing)
            db.session.commit()

        return jsonify({'success': True})

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
